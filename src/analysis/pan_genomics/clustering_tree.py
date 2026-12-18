# -*- coding: utf-8 -*-
"""
clustering_tree.py - 论文级生信层次聚类算法 (Hierarchical Clustering / UPGMA) 与受体靶点同源分析
1. 层次聚类: 采用生信标准 UPGMA (Average Linkage) 对相似度/亲缘矩阵重排序并生成树状图 (Dendrogram)
2. 受体靶点分析: 评估尾丝受体结合区两两相似度与同源亚群归类
"""
from typing import Dict, List, Any, Tuple, Optional, Union

from ...core.bio_runtime.upgma import upgma_cluster_from_similarity


def _tree_dict_to_legacy_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """将 core.bio_runtime.upgma 的 tree_dict 节点转换为前端 PhylogenyTreeSvg 期望的二叉树结构。"""
    children = node.get("children") or []
    if not children:
        leaf_id = str(node.get("name", ""))
        return {
            "id": leaf_id,
            "leaves": [leaf_id],
            "height": 0.0,
            "left": None,
            "right": None,
        }

    left_node = _tree_dict_to_legacy_node(children[0])
    right_node = _tree_dict_to_legacy_node(children[1]) if len(children) > 1 else None
    height = round(float(node.get("height", 0.0)), 2)
    leaves = list(left_node["leaves"]) + (list(right_node["leaves"]) if right_node else [])
    return {
        "id": str(node.get("name", "")),
        "leaves": leaves,
        "height": height,
        "left": left_node,
        "right": right_node,
        "distance": round(height * 2.0, 2),
    }


def upgma_hierarchical_clustering(
    matrix: Union[Dict[str, Dict[str, float]], Dict[str, Dict[str, Optional[float]]]],
    sample_ids: List[str]
) -> Tuple[List[str], Dict[str, Any]]:
    """
    UPGMA (Unweighted Pair Group Method with Arithmetic Mean) 层次聚类算法
    输入:
        matrix: 对称相似度矩阵 (0.0 ~ 100.0，允许远缘无同源时为 None)
        sample_ids: 样本 ID 列表
    输出:
        ordered_ids: 聚类树最佳叶子节点排序
        dendrogram_data: 树状图节点拓扑 (包含合并步骤、距离、分支高度)
    """
    n = len(sample_ids)
    if n <= 1:
        return sample_ids, {"nodes": [], "ordered_ids": sample_ids}

    ordered_ids, core_res = upgma_cluster_from_similarity(matrix, sample_ids)
    core_root = core_res.get("tree_dict") or core_res.get("root")
    legacy_root = _tree_dict_to_legacy_node(core_root) if isinstance(core_root, dict) else None

    merge_steps = [
        {
            "step": int(st.get("step", idx + 1)),
            "cluster_a": st.get("cluster_a"),
            "cluster_b": st.get("cluster_b"),
            "distance": round(float(st.get("distance", 0.0)), 2),
            "height": round(float(st.get("height", 0.0)), 2),
            "size": int(st.get("size", st.get("count", 0))),
        }
        for idx, st in enumerate(core_res.get("merge_steps") or [])
    ]

    return ordered_ids, {
        "root": legacy_root,
        "merge_steps": merge_steps,
        "ordered_ids": ordered_ids,
    }


def analyze_receptor_orthology(
    tail_matrix: Dict[str, Dict[str, Optional[float]]],
    ani_matrix: Union[Dict[str, Dict[str, float]], Dict[str, Dict[str, Optional[float]]]],
    sample_names: Dict[str, str]
) -> Dict[str, Any]:
    """
    分析受体结合蛋白两两相似度与分子靶点正交分类。

    当任一菌株未检出可比对受体蛋白（tail_score 为 None）时，归入 unassessed_pairs，
    绝不将其伪造为 0% 正交互补靶点。
    """
    sample_ids = list(sample_names.keys())
    orthogonal_pairs = []
    divergent_pairs = []
    overlapping_pairs = []
    unassessed_pairs = []

    for i, s1 in enumerate(sample_ids):
        for j, s2 in enumerate(sample_ids):
            if i >= j:
                continue

            tail_score = tail_matrix.get(s1, {}).get(s2)
            ani_score = ani_matrix.get(s1, {}).get(s2, 0.0)
            pair_name = f"{sample_names[s1]} & {sample_names[s2]}"

            if tail_score is None:
                unassessed_pairs.append({
                    "sample1": s1,
                    "sample2": s2,
                    "pair": pair_name,
                    "tail_identity": None,
                    "ani": ani_score,
                    "type": "待确认 (Unassessed)",
                    "desc": "至少一方未检出明确受体结合蛋白 (RBP)，暂不判定受体正交性。"
                })
            elif tail_score >= 75.0:
                overlapping_pairs.append({
                    "sample1": s1,
                    "sample2": s2,
                    "pair": pair_name,
                    "tail_identity": tail_score,
                    "ani": ani_score,
                    "type": "高度同源 (High Homology)",
                    "desc": "受体结合结构域序列一致性 ≥75%，预测吸附同类表面受体分子。"
                })
            elif 25.0 <= tail_score < 75.0:
                divergent_pairs.append({
                    "sample1": s1,
                    "sample2": s2,
                    "pair": pair_name,
                    "tail_identity": tail_score,
                    "ani": ani_score,
                    "type": "分化突变 (Divergent)",
                    "desc": f"受体结合域存在中度分化 ({tail_score}%)，可能识别同类受体的不同血清型位点。"
                })
            else:
                orthogonal_pairs.append({
                    "sample1": s1,
                    "sample2": s2,
                    "pair": pair_name,
                    "tail_identity": tail_score,
                    "ani": ani_score,
                    "type": "正交靶点 (Orthogonal)",
                    "desc": f"受体结合域高度分化/完全不同 (相似度 {tail_score}%)，预测识别正交非竞争宿主表面抗原。"
                })

    return {
        "orthogonal_pairs": orthogonal_pairs,
        "divergent_pairs": divergent_pairs,
        "overlapping_pairs": overlapping_pairs,
        "unassessed_pairs": unassessed_pairs,
        "total_evaluated_pairs": len(sample_ids) * (len(sample_ids) - 1) // 2
    }
