# -*- coding: utf-8 -*-
"""
Python 运行依赖单一事实源清单（100% 纯 Python 标准库实现）。

职责：
1. 统一定义核心启动依赖（CORE_STARTUP_MAP）、功能扩展依赖（FEATURE_MODULE_MAP）
   与分级可选重型/ML 依赖（OPTIONAL_MODULE_MAP）。
2. 提供毫秒级纯 importlib.util.find_spec 模块探测，不导入任何第三方库，
   确保在全新空虚拟环境或 python -I -S 隔离环境中稳定运行。
3. 提供 import 顶层名到 PyPI 分发名的规范化反查映射（IMPORT_TO_DIST_MAP）。
"""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Dict, Optional, Tuple, Union

logger = logging.getLogger(__name__)

ImportSpec = Union[str, Tuple[str, ...]]

# 核心启动必选依赖：缺失任何一项均会导致后端 Sidecar 无法启动或基础服务异常
CORE_STARTUP_MAP: Dict[str, ImportSpec] = {
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "pydantic": "pydantic",
    "starlette": "starlette",
    "python-multipart": ("python_multipart", "multipart"),
    "websockets": "websockets",
    "anyio": "anyio",
    "biopython": "Bio",
    "numpy": "numpy",
    "matplotlib": "matplotlib",
    "requests": "requests",
}

# 功能扩展依赖：覆盖 requirements.txt 中其余非 uv 运行时包，缺失时给出告警并降级对应功能
FEATURE_MODULE_MAP: Dict[str, ImportSpec] = {
    "pandas": "pandas",
    "openpyxl": "openpyxl",
    "xlrd": "xlrd",
    "python-docx": "docx",
    "beautifulsoup4": "bs4",
    "lxml": "lxml",
    "psutil": "psutil",
    "python-dotenv": "dotenv",
    "PyYAML": "yaml",
    "watchfiles": "watchfiles",
    "scipy": "scipy",
    "networkx": "networkx",
    "openai": "openai",
    "dashscope": "dashscope",
    "playwright": "playwright",
    "pypinyin": "pypinyin",
    "Pillow": "PIL",
    "httpx": "httpx",
    "qrcode": "qrcode",
    "python-barcode": "barcode",
    "pylibdmtx": "pylibdmtx",
    "PyMySQL": "pymysql",
    "cryptography": "cryptography",
    "certifi": "certifi",
}

# 分级可选重型/ML 与编译依赖：仅声明于 requirements-optional.txt，缺失不阻塞启动
OPTIONAL_MODULE_MAP: Dict[str, ImportSpec] = {
    "edlib": "edlib",
    "torch": "torch",
    "pyrodigal": "pyrodigal",
    "scikit-learn": "sklearn",
    "joblib": "joblib",
    "xgboost": "xgboost",
    "onnx": "onnx",
    "boto3": "boto3",
    "zstandard": "zstandard",
}

# 兼容既有的全量主清单映射（含 requirements.txt 除 uv 外的全部包）
MODULE_IMPORT_MAP: Dict[str, ImportSpec] = {
    **CORE_STARTUP_MAP,
    **FEATURE_MODULE_MAP,
}

OPTIONAL_MODULE_IMPORT_MAP: Dict[str, ImportSpec] = dict(OPTIONAL_MODULE_MAP)


def normalize_dist_name(name: str) -> str:
    """将 PyPI 包名规范化为小写连字符形式。"""
    return name.strip().replace("_", "-").lower()


def extract_req_name(spec: str) -> str:
    """从 requirements 约束条目中提取规范化 PyPI 分发名。"""
    cleaned = spec.split("#", 1)[0].split(";", 1)[0].strip()
    for sep in ("==", ">=", "<=", "~=", "!=", ">", "<", "[", " "):
        cleaned = cleaned.split(sep, 1)[0]
    return normalize_dist_name(cleaned)


def _build_import_to_dist_map() -> Dict[str, str]:
    """根据单一事实源映射自动生成 import 顶层名 -> 规范小写 PyPI 分发名反查表。"""
    mapping: Dict[str, str] = {}
    for dist_name, import_spec in {**MODULE_IMPORT_MAP, **OPTIONAL_MODULE_MAP}.items():
        norm_dist = normalize_dist_name(dist_name)
        candidates = (import_spec,) if isinstance(import_spec, str) else import_spec
        for mod_name in candidates:
            mapping[mod_name] = norm_dist
    return mapping


IMPORT_TO_DIST_MAP: Dict[str, str] = _build_import_to_dist_map()


def is_module_available(import_spec: ImportSpec) -> bool:
    """基于 importlib.util.find_spec 检测单个或备选顶层模块是否存在。"""
    candidates = (import_spec,) if isinstance(import_spec, str) else import_spec
    for mod_name in candidates:
        if not mod_name:
            continue
        try:
            if importlib.util.find_spec(mod_name) is not None:
                return True
        except (ImportError, ValueError, AttributeError) as exc:
            logger.debug("探测模块 %s 时发生异常: %s", mod_name, exc)
    return False


def parse_requirements_specs(req_path: Optional[Path] = None) -> Dict[str, str]:
    """以 UTF-8 解析 requirements 清单，返回 {规范小写包名: 原始依赖条目}。"""
    target = (
        req_path
        if req_path is not None
        else Path(__file__).resolve().parent.parent.parent / "requirements.txt"
    )
    specs: Dict[str, str] = {}
    if not target.is_file():
        return specs
    try:
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            dist_name = extract_req_name(line)
            if dist_name:
                specs[dist_name] = line
    except OSError as exc:
        logger.warning("读取依赖清单失败 (%s): %s", target, exc)
    return specs


def run_preflight_check(req_path: Optional[Path] = None) -> Dict[str, object]:
    """执行毫秒级纯 find_spec 启动预检，返回供桌面壳与 CLI 消费的结构化报告。"""
    declared_specs = parse_requirements_specs(req_path)

    missing_core = [
        pkg_name
        for pkg_name, import_spec in CORE_STARTUP_MAP.items()
        if not is_module_available(import_spec)
    ]
    missing_feature = [
        pkg_name
        for pkg_name, import_spec in FEATURE_MODULE_MAP.items()
        if not is_module_available(import_spec)
    ]

    python_version = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )
    return {
        "ok": len(missing_core) == 0,
        "python_executable": sys.executable,
        "python_version": python_version,
        "missing_core": missing_core,
        "missing_feature": missing_feature,
        "declared_count": len(declared_specs),
        "install_command": f'"{sys.executable}" -m pip install -r requirements.txt',
        "repair_command": f'"{sys.executable}" src/utils/verify_and_install_deps.py',
    }
