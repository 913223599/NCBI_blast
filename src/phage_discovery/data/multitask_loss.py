# -*- coding: utf-8 -*-
"""Kendall 同方差多任务不确定性损失模块（隔离 PyTorch 依赖，支持离线环境零 torch 导入）。"""

from __future__ import annotations

from typing import Optional, Sequence

import torch
from torch import nn


class HomoscedasticMultiTaskLoss(nn.Module):
    """
    Kendall et al. (CVPR 2018) 同方差任务不确定性自动加权损失函数：
    L_total = sum_i (0.5 * exp(-s_i) * L_i + 0.5 * s_i)，其中 s_i = log(sigma_i^2) 为可学习对数方差。
    """

    def __init__(
        self,
        num_tasks: int,
        init_log_vars: Optional[Sequence[float]] = None,
        min_log_var: float = -4.0,
        max_log_var: float = 4.0,
    ) -> None:
        super().__init__()
        if num_tasks < 1:
            raise ValueError("num_tasks must be >= 1")
        self.num_tasks = num_tasks
        self.min_log_var = min_log_var
        self.max_log_var = max_log_var
        if init_log_vars is not None:
            init_t = torch.tensor(list(init_log_vars), dtype=torch.float32)
            if init_t.numel() != self.num_tasks:
                raise ValueError("init_log_vars length must match num_tasks")
        else:
            init_t = torch.zeros(self.num_tasks, dtype=torch.float32)
        self.log_vars = nn.Parameter(init_t)

    def forward(self, losses: Sequence[torch.Tensor]) -> torch.Tensor:
        if len(losses) != self.num_tasks:
            raise ValueError(f"Expected {self.num_tasks} task losses, got {len(losses)}")
        total = torch.zeros((), dtype=losses[0].dtype, device=losses[0].device)
        for i, task_loss in enumerate(losses):
            s_i = torch.clamp(self.log_vars[i], min=self.min_log_var, max=self.max_log_var)
            precision = torch.exp(-s_i)
            total = total + 0.5 * precision * task_loss + 0.5 * s_i
        return total
