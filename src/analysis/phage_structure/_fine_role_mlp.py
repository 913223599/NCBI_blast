# -*- coding: utf-8 -*-
"""细粒度结构蛋白 ORF 角色解码网络（隔离 PyTorch 依赖，保障主模块离线可导入）。"""

from __future__ import annotations

import torch
import torch.nn as nn


class FineRoleOrfMLP(nn.Module):
    """基于 UnifiedJudge V4.3 逐 ORF 1207 维语义嵌入的 9 通道细粒度结构角色解码器。"""

    def __init__(
        self,
        in_dim: int = 1207,
        num_roles: int = 9,
    ) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.LayerNorm(in_dim),
            nn.Linear(in_dim, 256),
            nn.GELU(),
            nn.Dropout(0.25),
            nn.Linear(256, 128),
            nn.GELU(),
            nn.Dropout(0.20),
            nn.Linear(128, num_roles),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)
