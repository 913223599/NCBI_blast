# -*- coding: utf-8 -*-
"""
注释引擎抽象基类 (BaseAnnotationEngine)
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ....core.bio_runtime.process_control import CancellationToken, TaskCancelledError
from ..types import AnnotationRunRequest, FeatureItem


class BaseAnnotationEngine(ABC):
    """注释引擎通用基类（统一承载取消令牌绑定与子进程终止回调注册）"""

    def __init__(self, name: str) -> None:
        self.name = name
        self._cancel_token: Optional[CancellationToken] = None

    def bind_cancellation(self, token: Optional[CancellationToken]) -> None:
        """绑定流水线级取消令牌，使底层命令与常驻 Worker 可在取消时瞬间中止。"""
        self._cancel_token = token

    @property
    def cancel_event(self) -> Optional[threading.Event]:
        return self._cancel_token.event if self._cancel_token is not None else None

    def _is_cancelled(self) -> bool:
        return self._cancel_token is not None and self._cancel_token.is_set()

    def _raise_if_cancelled(self, message: str = "注释任务已被用户取消") -> None:
        if self._cancel_token is not None and self._cancel_token.is_set():
            raise TaskCancelledError(message)

    def _register_runner(self, runner: Any) -> Callable[[], None]:
        """向当前取消令牌注册 CommandRunner.terminate 回调，返回幂等注销函数。"""
        if self._cancel_token is None or runner is None:
            return lambda: None
        term_fn = getattr(runner, "terminate", None)
        if not callable(term_fn):
            return lambda: None
        return self._cancel_token.register(term_fn)

    @abstractmethod
    async def is_available(self) -> bool:
        """检查当前运行环境中该引擎是否就绪可用"""
        pass

    @abstractmethod
    async def run(
        self,
        input_fasta: Path,
        work_dir: Path,
        req: AnnotationRunRequest,
        threads: int,
        prefix: str,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None,
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """
        执行引擎分析
        返回: (features, generated_files_dict)
        """
        pass
