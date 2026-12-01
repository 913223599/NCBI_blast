# -*- coding: utf-8 -*-
"""
Python 环境依赖自动校验与国内镜像源补齐模块（兼容启动入口）
职责：
1. 优先委托给 src/utils/verify_and_install_deps.py 与 src/utils/dependency_manifest.py。
2. 支持透传 --preflight-json 输出单行 UTF-8 预检报告（缺失核心依赖返回退出码 2）。
3. 遵循无 Emoji 规范与 UTF-8 编码。
"""

import argparse
import importlib.util
import io
import json
import logging
import sys
from pathlib import Path
import subprocess

logger = logging.getLogger(__name__)

# 强制 UTF-8 标准输出
if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8")
if isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr.reconfigure(encoding="utf-8")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from src.utils.dependency_manifest import (
        CORE_STARTUP_MAP,
        MODULE_IMPORT_MAP,
        is_module_available as _manifest_module_available,
        run_preflight_check as _manifest_preflight_check,
    )
except ImportError:
    CORE_STARTUP_MAP = {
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
    MODULE_IMPORT_MAP = {
        **CORE_STARTUP_MAP,
        "pandas": "pandas",
        "openpyxl": "openpyxl",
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
    }
    _manifest_module_available = None
    _manifest_preflight_check = None

# 国内镜像源配置
PRIMARY_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"
PRIMARY_TRUSTED_HOST = "pypi.tuna.tsinghua.edu.cn"
FALLBACK_INDEX_URL = "https://mirrors.aliyun.com/pypi/simple/"
FALLBACK_TRUSTED_HOST = "mirrors.aliyun.com"


def _fallback_module_available(import_spec):
    candidates = (import_spec,) if isinstance(import_spec, str) else import_spec
    for mod_name in candidates:
        try:
            if importlib.util.find_spec(mod_name) is not None:
                return True
        except Exception as exc:
            logger.debug("探测模块 %s 时发生异常: %s", mod_name, exc)
    return False


def check_missing_modules():
    """检测缺失的依赖模块"""
    checker = _manifest_module_available or _fallback_module_available
    return [
        pkg_name
        for pkg_name, import_spec in MODULE_IMPORT_MAP.items()
        if not checker(import_spec)
    ]


def install_requirements(req_file: Path):
    """使用国内镜像源安装依赖"""
    print(f"[INFO] 正在通过清华镜像源 ({PRIMARY_INDEX_URL}) 下载补齐 Python 依赖...")
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "-r",
        str(req_file),
        "-i",
        PRIMARY_INDEX_URL,
        "--trusted-host",
        PRIMARY_TRUSTED_HOST,
        "--extra-index-url",
        FALLBACK_INDEX_URL,
    ]

    try:
        ret = subprocess.run(cmd, check=False)
        if ret.returncode != 0:
            print("[WARN] 清华源安装出现异常，尝试切换至阿里云备用镜像源...")
            cmd_fallback = [
                sys.executable,
                "-m",
                "pip",
                "install",
                "-r",
                str(req_file),
                "-i",
                FALLBACK_INDEX_URL,
                "--trusted-host",
                FALLBACK_TRUSTED_HOST,
            ]
            ret_fallback = subprocess.run(cmd_fallback, check=False)
            if ret_fallback.returncode != 0:
                print(f"[ERROR] 依赖安装失败，退出码: {ret_fallback.returncode}")
                return False
        return True
    except Exception as e:
        print(f"[ERROR] 执行 pip install 发生异常: {e}")
        return False


def main(argv=None):
    project_root = Path(__file__).resolve().parent.parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    raw_argv = sys.argv[1:] if argv is None else argv

    try:
        from src.utils.verify_and_install_deps import main as primary_main

        return int(primary_main(raw_argv))
    except ImportError:
        pass

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--preflight-json", action="store_true")
    known, _ = parser.parse_known_args(raw_argv)

    req_file = project_root / "requirements.txt"
    if known.preflight_json:
        if _manifest_preflight_check is not None:
            report = _manifest_preflight_check(req_file)
        else:
            missing_all = check_missing_modules()
            missing_core = [p for p in missing_all if p in CORE_STARTUP_MAP]
            missing_feature = [p for p in missing_all if p not in CORE_STARTUP_MAP]
            report = {
                "ok": len(missing_core) == 0,
                "python_executable": sys.executable,
                "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
                "missing_core": missing_core,
                "missing_feature": missing_feature,
                "install_command": f'"{sys.executable}" -m pip install -r requirements.txt',
                "repair_command": f'"{sys.executable}" src/utils/verify_and_install_deps.py',
            }
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report.get("ok") else 2

    if not req_file.exists():
        print(f"[WARN] 未找到 requirements.txt 文件: {req_file}")
        return 0

    missing = check_missing_modules()
    if not missing:
        print("[INFO] Python 所有核心依赖包已完整就绪。")
    else:
        print(f"[WARN] 检测到缺失的 Python 依赖包 ({len(missing)}项): {', '.join(missing)}")
        success = install_requirements(req_file)
        if not success:
            return 1

        # 安装完成后再次验证
        remaining_missing = check_missing_modules()
        if remaining_missing:
            print(f"[ERROR] 仍有未安装成功的包: {', '.join(remaining_missing)}")
            return 1

        print("[INFO] Python 依赖包已全部自动补齐成功。")

    try:
        from src.utils.headless_browser_manager import repair_headless_browser

        rep = repair_headless_browser(project_root=project_root, probe_launch=False, progress_cb=print)
        if rep.get("ready"):
            print(f"[INFO] 无头浏览器就绪 ({rep.get('mode')})。")
        elif rep.get("enabled", True):
            print("[WARN] 无头浏览器尚未完全就绪，可在界面「无头浏览器自检与修复」中重试。")
    except Exception as exc:
        print(f"[WARN] 无头浏览器检查异常（忽略继续启动）: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
