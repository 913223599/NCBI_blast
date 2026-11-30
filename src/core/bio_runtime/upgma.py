# -*- coding: utf-8 -*-
"""
UPGMA（Unweighted Pair Group Method with Arithmetic Mean）向量化聚类引擎
(src.core.bio_runtime.upgma)

统一替代分散在 pan_genomics/clustering_tree 与 phylo/engines/tree/nj 中的 UPGMA 逻辑：
- 复用 src.core.resource_guard.GpuGuard 实现可选 CUDA 加速与安全 NumPy CPU 回退；
- 统一产出 ordered_indices, ordered_labels, merge_steps, linkage_matrix, tree_dict, newick；
- 正确处理 n == 0, 1, 2 与 n >= 3，输入非法维度/NaN/Inf 抛出标准 ValueError。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from ..resource_guard import GpuGuard

logger = logging.getLogger("core.bio_runtime.upgma")

GPU_TREE_MIN_TAXA = 64
GPU_TREE_MIN_FREE_VRAM_MB = 512

_NEWICK_SPECIAL_RE = re.compile(r"[\s(),:;'\[\]]")


@dataclass
class _UpgmaNode:
    cluster_id: int
    name: str
    height: float = 0.0
    length: float = 0.0
    count: int = 1
    children: List["_UpgmaNode"] = field(default_factory=list)
    leaf_index: Optional[int] = None


def _escape_newick_label(label: str) -> str:
    if not label:
        return ""
    if _NEWICK_SPECIAL_RE.search(label):
        escaped = label.replace("'", "''")
        return f"'{escaped}'"
    return label


def _node_to_newick(node: _UpgmaNode, *, is_root: bool = True) -> str:
    if not node.children:
        lbl = _escape_newick_label(node.name)
        return f"{lbl}:{max(0.0, node.length):.6f}"
    inner = ",".join(_node_to_newick(child, is_root=False) for child in node.children)
    if is_root:
        return f"({inner});"
    return f"({inner}):{max(0.0, node.length):.6f}"


def _node_to_tree_dict(node: _UpgmaNode) -> Dict[str, Any]:
    return {
        "name": node.name,
        "height": round(float(node.height), 6),
        "length": round(float(node.length), 6),
        "count": int(node.count),
        "children": [_node_to_tree_dict(child) for child in node.children],
    }


def _collect_leaf_order(node: _UpgmaNode, out_indices: List[int]) -> None:
    if not node.children:
        if node.leaf_index is not None:
            out_indices.append(node.leaf_index)
        return
    for child in node.children:
        _collect_leaf_order(child, out_indices)


def should_use_cuda_for_upgma(n: int, use_gpu: bool) -> bool:
    """判定当前矩阵规模与空闲显存是否适合启用 PyTorch CUDA UPGMA 加速。"""
    if not use_gpu or n < GPU_TREE_MIN_TAXA:
        return False
    gpu_info = GpuGuard.probe()
    if not gpu_info.get("available"):
        return False
    free_vram_mb = int(gpu_info.get("free_vram_mb", 0))
    if free_vram_mb < GPU_TREE_MIN_FREE_VRAM_MB:
        return False
    est_bytes = 3 * 8 * n * n + n * n
    budget_bytes = int(free_vram_mb * 0.4 * 1024 * 1024)
    return est_bytes <= budget_bytes


def _validate_distance_matrix(
    dist_matrix: Any,
    label_list: List[str],
) -> Optional[np.ndarray]:
    n = len(label_list)
    arr = np.asarray(dist_matrix, dtype=np.float64)

    if n == 0:
        if arr.size != 0:
            raise ValueError(f"标签为空时距离矩阵必须为空，当前形状: {arr.shape}")
        if arr.ndim == 2 and arr.shape != (0, 0):
            raise ValueError(f"空标签对应的二维距离矩阵形状应为 (0, 0)，当前: {arr.shape}")
        return None

    if arr.ndim != 2 or arr.shape != (n, n):
        raise ValueError(f"距离矩阵必须为 ({n}, {n}) 方阵，当前形状: {arr.shape}")

    if not np.all(np.isfinite(arr)):
        raise ValueError("距离矩阵包含 NaN 或 Inf，无法执行 UPGMA 聚类")

    sym = 0.5 * (arr + arr.T)
    sym = np.maximum(0.0, sym)
    np.fill_diagonal(sym, 0.0)
    return sym


def _run_upgma_numpy(
    D: np.ndarray,
    label_list: List[str],
) -> Tuple[_UpgmaNode, List[Dict[str, Any]], List[List[float]]]:
    n = len(label_list)
    W = np.array(D, dtype=np.float64, copy=True)
    np.fill_diagonal(W, np.inf)

    active = np.ones(n, dtype=bool)
    sizes: List[int] = [1] * n
    heights: List[float] = [0.0] * n
    cluster_ids: List[int] = list(range(n))
    nodes: List[_UpgmaNode] = [
        _UpgmaNode(cluster_id=i, name=label_list[i], height=0.0, length=0.0, count=1, leaf_index=i)
        for i in range(n)
    ]

    merge_steps: List[Dict[str, Any]] = []
    linkage_matrix: List[List[float]] = []

    for step in range(n - 1):
        flat_idx = int(np.argmin(W))
        i, j = divmod(flat_idx, n)
        if i > j:
            i, j = j, i

        d_ij = float(W[i, j])
        new_height = max(heights[i], heights[j], 0.5 * d_ij)

        c1_id = cluster_ids[i]
        c2_id = cluster_ids[j]
        left_node = nodes[i]
        right_node = nodes[j]
        if c1_id > c2_id:
            c1_id, c2_id = c2_id, c1_id
            left_node, right_node = right_node, left_node

        left_node.length = max(0.0, new_height - left_node.height)
        right_node.length = max(0.0, new_height - right_node.height)

        new_cid = n + step
        new_count = sizes[i] + sizes[j]
        merged = _UpgmaNode(
            cluster_id=new_cid,
            name=f"NODE_{new_cid}",
            height=new_height,
            length=0.0,
            count=new_count,
            children=[left_node, right_node],
        )

        linkage_matrix.append([float(c1_id), float(c2_id), float(d_ij), float(new_count)])
        merge_steps.append(
            {
                "step": step + 1,
                "cluster_a": left_node.name,
                "cluster_b": right_node.name,
                "c1": int(c1_id),
                "c2": int(c2_id),
                "distance": round(d_ij, 6),
                "height": round(new_height, 6),
                "count": new_count,
                "size": new_count,
            }
        )

        w_i = float(sizes[i])
        w_j = float(sizes[j])
        nodes[i] = merged
        sizes[i] = new_count
        heights[i] = new_height
        cluster_ids[i] = new_cid
        active[j] = False

        if step < n - 2:
            rem = active.copy()
            rem[i] = False
            d_new = np.maximum(0.0, (w_i * W[i, rem] + w_j * W[j, rem]) / (w_i + w_j))
            W[i, :] = np.inf
            W[:, i] = np.inf
            W[i, rem] = d_new
            W[rem, i] = d_new
            W[j, :] = np.inf
            W[:, j] = np.inf

    root_idx = int(np.flatnonzero(active)[0])
    return nodes[root_idx], merge_steps, linkage_matrix


def _run_upgma_cuda(
    D: np.ndarray,
    label_list: List[str],
) -> Tuple[_UpgmaNode, List[Dict[str, Any]], List[List[float]]]:
    import torch  # type: ignore

    n = len(label_list)
    W_np = np.array(D, dtype=np.float64, copy=True)
    np.fill_diagonal(W_np, np.inf)

    nodes: List[_UpgmaNode] = [
        _UpgmaNode(cluster_id=i, name=label_list[i], height=0.0, length=0.0, count=1, leaf_index=i)
        for i in range(n)
    ]
    sizes: List[int] = [1] * n
    heights: List[float] = [0.0] * n
    cluster_ids: List[int] = list(range(n))

    merge_steps: List[Dict[str, Any]] = []
    linkage_matrix: List[List[float]] = []

    device = torch.device("cuda")
    W_gpu: Any = None
    active: Any = None
    rem: Any = None
    d_new: Any = None

    try:
        with torch.no_grad():
            W_gpu = torch.from_numpy(W_np).to(device=device, dtype=torch.float64)
            active = torch.ones(n, dtype=torch.bool, device=device)

            for step in range(n - 1):
                flat_idx = int(torch.argmin(W_gpu).item())
                i, j = divmod(flat_idx, n)
                if i > j:
                    i, j = j, i

                d_ij = float(W_gpu[i, j].item())
                new_height = max(heights[i], heights[j], 0.5 * d_ij)

                c1_id = cluster_ids[i]
                c2_id = cluster_ids[j]
                left_node = nodes[i]
                right_node = nodes[j]
                if c1_id > c2_id:
                    c1_id, c2_id = c2_id, c1_id
                    left_node, right_node = right_node, left_node

                left_node.length = max(0.0, new_height - left_node.height)
                right_node.length = max(0.0, new_height - right_node.height)

                new_cid = n + step
                new_count = sizes[i] + sizes[j]
                merged = _UpgmaNode(
                    cluster_id=new_cid,
                    name=f"NODE_{new_cid}",
                    height=new_height,
                    length=0.0,
                    count=new_count,
                    children=[left_node, right_node],
                )

                linkage_matrix.append([float(c1_id), float(c2_id), float(d_ij), float(new_count)])
                merge_steps.append(
                    {
                        "step": step + 1,
                        "cluster_a": left_node.name,
                        "cluster_b": right_node.name,
                        "c1": int(c1_id),
                        "c2": int(c2_id),
                        "distance": round(d_ij, 6),
                        "height": round(new_height, 6),
                        "count": new_count,
                        "size": new_count,
                    }
                )

                w_i = float(sizes[i])
                w_j = float(sizes[j])
                nodes[i] = merged
                sizes[i] = new_count
                heights[i] = new_height
                cluster_ids[i] = new_cid
                active[j] = False

                if step < n - 2:
                    rem = active.clone()
                    rem[i] = False
                    d_new = torch.clamp((w_i * W_gpu[i, rem] + w_j * W_gpu[j, rem]) / (w_i + w_j), min=0.0)
                    W_gpu[i, :] = float("inf")
                    W_gpu[:, i] = float("inf")
                    W_gpu[i, rem] = d_new
                    W_gpu[rem, i] = d_new
                    W_gpu[j, :] = float("inf")
                    W_gpu[:, j] = float("inf")

            root_idx = int(torch.nonzero(active, as_tuple=False).flatten()[0].item())
            return nodes[root_idx], merge_steps, linkage_matrix
    finally:
        del W_gpu, active, rem, d_new
        GpuGuard.release_vram()


def upgma_cluster_from_distance(
    dist_matrix: Any,
    labels: Sequence[str],
    *,
    use_gpu: bool = False,
) -> Dict[str, Any]:
    """
    基于方阵距离矩阵执行 UPGMA 层次聚类。

    返回字段：
    - ``ordered_indices``: 聚类叶子排序索引 (List[int])
    - ``ordered_labels``: 聚类叶子排序标签 (List[str])
    - ``merge_steps``: 逐步合并元数据列表
    - ``linkage_matrix``: (N-1) x 4 标准 SciPy 风格 linkage 数组 ``[c1, c2, dist, count]``
    - ``tree_dict``: 递归 ``name/children/height/count`` 树结构
    - ``newick``: 标准 Newick 格式树字符串
    """
    label_list = [str(lbl) for lbl in labels]
    sym = _validate_distance_matrix(dist_matrix, label_list)
    n = len(label_list)

    if n == 0:
        return {
            "ordered_indices": [],
            "ordered_labels": [],
            "ordered_ids": [],
            "merge_steps": [],
            "linkage_matrix": [],
            "tree_dict": None,
            "root": None,
            "newick": ";",
        }

    if n == 1:
        single_dict = {
            "name": label_list[0],
            "height": 0.0,
            "length": 0.0,
            "count": 1,
            "children": [],
        }
        return {
            "ordered_indices": [0],
            "ordered_labels": [label_list[0]],
            "ordered_ids": [label_list[0]],
            "merge_steps": [],
            "linkage_matrix": [],
            "tree_dict": single_dict,
            "root": single_dict,
            "newick": f"{_escape_newick_label(label_list[0])}:0.000000;",
        }

    assert sym is not None
    if should_use_cuda_for_upgma(n, use_gpu):
        try:
            root, merge_steps, linkage_matrix = _run_upgma_cuda(sym, label_list)
        except Exception as exc:
            logger.warning("CUDA UPGMA 聚类失败，自动回退至 NumPy CPU 引擎: %s", exc)
            GpuGuard.release_vram()
            root, merge_steps, linkage_matrix = _run_upgma_numpy(sym, label_list)
    else:
        root, merge_steps, linkage_matrix = _run_upgma_numpy(sym, label_list)

    ordered_indices: List[int] = []
    _collect_leaf_order(root, ordered_indices)
    ordered_labels = [label_list[idx] for idx in ordered_indices]
    tree_dict = _node_to_tree_dict(root)
    newick = _node_to_newick(root, is_root=True)

    return {
        "ordered_indices": ordered_indices,
        "ordered_labels": ordered_labels,
        "ordered_ids": list(ordered_labels),
        "merge_steps": merge_steps,
        "linkage_matrix": linkage_matrix,
        "tree_dict": tree_dict,
        "root": tree_dict,
        "newick": newick,
    }


def upgma_cluster_from_similarity(
    sim_dict: Mapping[str, Mapping[str, Optional[float]]],
    sample_ids: Sequence[str],
    *,
    use_gpu: bool = False,
) -> Tuple[List[str], Dict[str, Any]]:
    """
    基于成对百分比相似度字典 (0.0 ~ 100.0，缺失/None 视作 0.0) 执行 UPGMA 聚类。

    返回 ``(ordered_labels, cluster_result_dict)``。
    """
    samples = [str(s) for s in sample_ids]
    n = len(samples)
    if n == 0:
        empty_res = upgma_cluster_from_distance([], [], use_gpu=False)
        return [], empty_res

    dist = np.zeros((n, n), dtype=np.float64)
    for i in range(n):
        s1 = samples[i]
        row1 = sim_dict.get(s1, {})
        for j in range(i + 1, n):
            s2 = samples[j]
            raw_val = row1.get(s2) if isinstance(row1, Mapping) else None
            if raw_val is None:
                row2 = sim_dict.get(s2, {})
                raw_val = row2.get(s1) if isinstance(row2, Mapping) else None
            ident = float(raw_val) if raw_val is not None else 0.0
            d_val = max(0.0, 100.0 - ident)
            dist[i, j] = d_val
            dist[j, i] = d_val

    result = upgma_cluster_from_distance(dist, samples, use_gpu=use_gpu)
    return list(result["ordered_labels"]), result


__all__ = [
    "GPU_TREE_MIN_FREE_VRAM_MB",
    "GPU_TREE_MIN_TAXA",
    "should_use_cuda_for_upgma",
    "upgma_cluster_from_distance",
    "upgma_cluster_from_similarity",
]
