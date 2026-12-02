# -*- coding: utf-8 -*-
"""
斑马标签打印全局配置与物理点阵规格定义。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from src.core.resource_guard import get_safe_cpu_budget

PROJECT_ROOT = Path(__file__).resolve().parents[5]
LABEL_PRINT_DATA_DIR = PROJECT_ROOT / "data" / "label_print"
CHECKPOINT_DIR = LABEL_PRINT_DATA_DIR / "checkpoints"
CUSTOM_TEMPLATES_DIR = LABEL_PRINT_DATA_DIR / "templates"
LABEL_PRINT_RUNTIME_DIR = PROJECT_ROOT / "tools" / "runtime" / "label_print"


class LabelSpec(BaseModel):
    """标签物理规格与点阵换算模型（默认 203 DPI / 8 dots/mm）。"""

    dpi: int = Field(default=203, description="打印机分辨率 DPI，GT820 默认为 203 DPI")
    dpmm: float = Field(default=8.0, description="每毫米点数 (203 DPI 约为 8 dots/mm)")
    columns: int = Field(default=2, ge=1, le=3, description="列数: 1 为单列，2 为双列")

    single_width_mm: float = Field(default=30.0, gt=0, description="单标签宽度 (mm)")
    single_height_mm: float = Field(default=15.0, gt=0, description="单标签高度 (mm)")

    col_gap_mm: float = Field(default=2.0, ge=0, description="双列水平列间距 (mm)")
    row_gap_mm: float = Field(default=2.0, ge=0, description="垂直行间距 Gap (mm)")

    offset_x_dots: int = Field(default=0, description="水平整体偏移微调 (dots)")
    offset_y_dots: int = Field(default=0, description="垂直整体偏移微调 (dots)")

    darkness: int = Field(default=15, ge=0, le=30, description="打印浓度 (0-30)")
    speed: int = Field(default=3, ge=1, le=8, description="打印速度 (inch/s)")

    is_combo: bool = Field(default=False, description="是否为连体管身+顶盖贴模切耗材")
    body_width_mm: float = Field(default=23.0, gt=0, description="连体耗材左侧管身宽度 (mm)")
    cap_diameter_mm: float = Field(default=9.5, gt=0, description="连体耗材右侧顶盖圆直径 (mm)")

    @model_validator(mode="before")
    @classmethod
    def normalize_spec_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if "width_mm" in normalized and "single_width_mm" not in normalized:
            normalized["single_width_mm"] = normalized["width_mm"]
        if "height_mm" in normalized and "single_height_mm" not in normalized:
            normalized["single_height_mm"] = normalized["height_mm"]
        if "offsetX" in normalized and "offset_x_dots" not in normalized:
            normalized["offset_x_dots"] = int(normalized["offsetX"])
        if "offsetY" in normalized and "offset_y_dots" not in normalized:
            normalized["offset_y_dots"] = int(normalized["offsetY"])
        return normalized

    @property
    def single_width_dots(self) -> int:
        """单标签宽度点阵数 (30mm * 8 = 240 dots)。"""
        return int(round(self.single_width_mm * self.dpmm))

    @property
    def single_height_dots(self) -> int:
        """单标签高度点阵数 (15mm * 8 = 120 dots)。"""
        return int(round(self.single_height_mm * self.dpmm))

    @property
    def col_gap_dots(self) -> int:
        """列间距点阵数 (2mm * 8 = 16 dots)。"""
        return int(round(self.col_gap_mm * self.dpmm))

    @property
    def row_gap_dots(self) -> int:
        """行间距点阵数 (2mm * 8 = 16 dots)。"""
        return int(round(self.row_gap_mm * self.dpmm))

    @property
    def total_width_dots(self) -> int:
        """介质总宽度点阵数。"""
        if self.columns <= 1:
            return self.single_width_dots
        return (self.single_width_dots * self.columns) + (
            self.col_gap_dots * max(0, self.columns - 1)
        )

    @property
    def col2_x_offset_dots(self) -> int:
        """右列 (第2列) 原点 X 坐标偏移量。"""
        return self.single_width_dots + self.col_gap_dots

    @property
    def body_width_dots(self) -> int:
        """连体管身标签区宽度点阵数。"""
        return int(round(self.body_width_mm * self.dpmm))


class LabelPrintConfig(BaseModel):
    """标签打印引擎默认运行时配置。"""

    printer_name: str = "ZDesigner GT820 (ZPL)"
    label_spec: LabelSpec = Field(default_factory=LabelSpec)
    batch_chunk_size: int = Field(default=50, description="批量数据分片落盘保护大小")
    max_workers: int = Field(
        default_factory=get_safe_cpu_budget,
        description="多核光栅化最大工作进程数",
    )


DEFAULT_LABEL_PRINT_CONFIG = LabelPrintConfig()
