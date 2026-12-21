# -*- coding: utf-8 -*-
# NGCS Spectral Module: Graph Laplacian Spectral Harmonic Gauge (Topological Invariance)

import logging

import numpy as np

logger = logging.getLogger("Assembly.NGCS.Spectral.Gauge")


def solve_spectral_harmonic_gauge(subG, node_list):
    """
    Computes continuous 1D manifold coordinates using normalized Graph Laplacian.

    Distinguishes true Circular S^1 manifolds from Linear R^1 chromosomes
    using spectral embedding geometry and physical endpoint boundary connectivity.

    Returns:
      angles_dict: {read_id: theta in [0, 2*pi) for S^1, or x in [0, 1] for R^1}
      is_circular: bool
      spectral_gap: float
    """
    n = len(node_list)
    if n < 3:
        return {r: float(i) / max(1, n) * 2 * np.pi for i, r in enumerate(node_list)}, False, 0.0

    # 离线 CI 兼容：scipy.sparse / scipy.sparse.linalg 延迟到函数内导入
    import scipy.sparse as sp  # type: ignore
    import scipy.sparse.linalg as sla  # type: ignore

    node_to_idx = {r: i for i, r in enumerate(node_list)}

    # 1. Build Sparse Adjacency Matrix with deterministic edge ordering
    edge_list = sorted(subG.edges(data=True), key=lambda e: (e[0], e[1]))
    rows, cols, data = [], [], []
    for u, v, d in edge_list:
        if u in node_to_idx and v in node_to_idx:
            i, j = node_to_idx[u], node_to_idx[v]
            w = float(d.get("weight", 1.0))
            rows.extend([i, j])
            cols.extend([j, i])
            data.extend([w, w])

    A = sp.csr_matrix((data, (rows, cols)), shape=(n, n))
    degrees = np.array(A.sum(axis=1)).flatten()
    degrees[degrees == 0] = 1.0

    D_inv_sqrt = sp.diags(1.0 / np.sqrt(degrees))
    L_norm = sp.eye(n) - D_inv_sqrt @ A @ D_inv_sqrt

    try:
        # 统一使用稀疏特征分解 eigsh（小矩阵走 numpy eigh），避免多进程 worker 触发 CUDA fork 死锁与显存溢出
        if n <= 4:
            vals, vecs = np.linalg.eigh(L_norm.toarray())
        else:
            rng = np.random.RandomState(42)
            v0 = rng.standard_normal(n)
            norm_v0 = np.linalg.norm(v0)
            if norm_v0 > 1e-7:
                v0 = v0 / norm_v0
            k_modes = min(4, n - 1)
            vals, vecs = sla.eigsh(L_norm, k=k_modes, which="SM", tol=1e-5, maxiter=5000, v0=v0)  # type: ignore[arg-type]
        idx = np.argsort(vals)
        vals, vecs = vals[idx], vecs[:, idx]

        if len(vals) < 3:
            return {node_list[i]: float(i) / n * 2 * np.pi for i in range(n)}, False, 0.0

        v1 = vecs[:, 1]
        v2 = vecs[:, 2]

        # Sign Canonicalization: Enforce component with largest magnitude to be positive
        max_idx_1 = int(np.argmax(np.abs(v1)))
        if v1[max_idx_1] < 0:
            v1 = -v1
        max_idx_2 = int(np.argmax(np.abs(v2)))
        if v2[max_idx_2] < 0:
            v2 = -v2

        # 3. Continuous 2D Phase Angle on S^1 with Canonical Anchor Gauge Fixing
        thetas = np.arctan2(v2, v1) % (2 * np.pi)

        # Anchor phase 0 to deterministic reference node (lexicographically smallest node ID)
        anchor_idx = min(range(n), key=lambda i: node_list[i])
        anchor_theta = thetas[anchor_idx]
        thetas = (thetas - anchor_theta) % (2 * np.pi)

        angles_dict = {node_list[i]: float(thetas[i]) for i in range(n)}

        # Rigorous Mathematical S^1 vs R^1 Topology Detection:
        # Ring has degenerate lambda_2 ~= lambda_3, constant 2D harmonic radius r = sqrt(v1^2 + v2^2), and uniform degree
        radius = np.sqrt(v1**2 + v2**2)
        rad_std_norm = float(np.std(radius) / max(1e-7, np.mean(radius)))
        deg_min_ratio = float(min(degrees) / max(1e-7, np.median(degrees)))
        ratio_2_3 = float(vals[1] / max(1e-7, vals[2])) if len(vals) > 2 else 0.0

        is_circular = (ratio_2_3 >= 0.75) and (rad_std_norm <= 0.15) and (deg_min_ratio >= 0.50)
        spec_gap = float(vals[2] - vals[1]) if len(vals) > 2 else float(vals[1])
        return angles_dict, is_circular, spec_gap
    except Exception as exc:
        logger.debug("谱谐波规范求解失败，回退线性排序 (n=%d): %s", n, exc)
        angles_dict = {node_list[i]: float(i) / n * 2 * np.pi for i in range(n)}
        return angles_dict, False, 0.0
