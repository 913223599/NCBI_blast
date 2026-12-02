# -*- coding: utf-8 -*-
"""
双列排版与调度引擎：负责单/双列标签的数据配对、多份打印重复调度与分片流式切片。
"""
from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .config import DEFAULT_LABEL_PRINT_CONFIG, LabelSpec


class LayoutEngine:
    """双列标签排版与任务调度引擎。"""

    def __init__(self, spec: Optional[LabelSpec] = None) -> None:
        self.spec = spec or DEFAULT_LABEL_PRINT_CONFIG.label_spec

    @staticmethod
    def expand_items_with_copies(
        items: Sequence[Dict[str, Any]],
        copies: int = 1,
        repeat_mode: str = "item_first",
    ) -> List[Dict[str, Any]]:
        """
        根据打印份数与重复模式扩展数据项列表：
        - item_first（逐个重复）: [A, A, B, B]
        - set_first（逐份重复）: [A, B, A, B]
        """
        if not items or copies <= 1:
            return [dict(item) for item in items]

        expanded: List[Dict[str, Any]] = []
        if repeat_mode == "set_first":
            for _ in range(copies):
                for item in items:
                    expanded.append(dict(item))
        else:
            for item in items:
                for _ in range(copies):
                    expanded.append(dict(item))
        return expanded

    @staticmethod
    def pair_items_sequential(
        items: Sequence[Dict[str, Any]],
        mode: str = "dual_sequential",
    ) -> List[Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]]:
        """
        将单标签数据流转换为双列行配对列表 [(left_item, right_item), ...]：
        - dual_sequential: 双列依次排布 (1左, 2右, 3左, 4右)
        - dual_duplicate: 双列镜像相同 (1左1右, 2左2右)
        - left_only: 仅打左列
        - right_only: 仅打右列
        """
        pairs: List[Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]] = []
        if not items:
            return pairs

        if mode == "dual_sequential":
            for i in range(0, len(items), 2):
                left = items[i]
                right = items[i + 1] if (i + 1) < len(items) else None
                pairs.append((left, right))
        elif mode == "dual_duplicate":
            for item in items:
                pairs.append((item, item))
        elif mode == "left_only":
            for item in items:
                pairs.append((item, None))
        elif mode == "right_only":
            for item in items:
                pairs.append((None, item))
        else:
            for i in range(0, len(items), 2):
                left = items[i]
                right = items[i + 1] if (i + 1) < len(items) else None
                pairs.append((left, right))
        return pairs

    @staticmethod
    def chunk_stream(
        pairs: Sequence[Any],
        chunk_size: int = 50,
    ) -> Iterator[Sequence[Any]]:
        """对排版行进行分片流式切分，用于批量落盘与断点保护。"""
        safe_chunk = max(1, int(chunk_size))
        for i in range(0, len(pairs), safe_chunk):
            yield pairs[i : i + safe_chunk]
