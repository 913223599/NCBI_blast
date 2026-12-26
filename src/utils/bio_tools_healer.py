# -*- coding: utf-8 -*-
"""
外部生信工具与运行时环境自检自修复模块

单一职责：
1. 修复 tools/ncbi_dist/bin/sra-tools 缺失同目录运行库 DLL (如 libwinpthread-1.dll) 问题；
2. 检验并修复 vendor/ete4 在当前虚拟环境 site-packages 中的 .pth 路径绑定；
3. 检查并自愈进化树/比对外部二进制工具 (FastTree.exe, muscle.exe, mafft.exe, iqtree.exe, mb.exe)；
4. 全盘自动定位本地 BLAST+ 与 Git 命令行工具，并将有效路径持久化回写 config.json；
5. 非阻塞探测 WSL 生信工具链与 PyTorch/CUDA GPU 可用性。

全程使用 UTF-8 编码、零 Emoji 表情、相对路径优先。
"""
import glob
import hashlib
import json
import os
import re
import shutil
import site
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import logging
logger = logging.getLogger(__name__)

EXTERNAL_BINARY_SOURCES: Dict[str, Dict[str, Any]] = {
    "iqtree.exe": {
        "url": "https://github.com/iqtree/iqtree2/releases/download/v2.2.0/iqtree-2.2.0-Windows.zip",
        "is_zip": True,
        "pattern": "iqtree",
        "exclude": ("mpi", "click"),
    },
    "mb.exe": {
        "url": "https://github.com/NBISweden/MrBayes/releases/download/v3.2.7/MrBayes-3.2.7-WIN.zip",
        "is_zip": True,
        "pattern": "mb",
        "prefer": "win64",
        "exclude": ("mpi",),
    },
    "muscle.exe": {
        "url": "https://github.com/rcedgar/muscle/releases/download/v5.1/muscle5.1.win64.exe",
        "is_zip": False,
    },
    "mafft.exe": {
        "url": "https://mafft.cbrc.jp/alignment/software/mafft-7.526-win64-signed.zip",
        "is_zip": True,
        "pattern": "mafft",
        "exclude": ("mpi",),
    },
}


def _find_site_packages_dir() -> Optional[Path]:
    """定位当前 Python 运行环境可写的 site-packages 目录（兼容 venv/uv 及各类链接模式）。"""
    candidates: List[Path] = []
    # 1. sys.prefix 始终指向当前激活的虚拟环境根目录（不会被 exe 硬/软链接 .resolve() 穿透回基础 Python）
    if sys.prefix:
        candidates.append(Path(sys.prefix) / "Lib" / "site-packages")
    # 2. site.getsitepackages() 返回当前环境标准包路径
    try:
        for sp in site.getsitepackages():
            candidates.append(Path(sp))
    except Exception as exc:
        logger.debug("获取 site.getsitepackages() 失败: %s", exc)
    # 3. 兜底使用未经 resolve() 的 sys.executable 上两级目录
    exe_root = Path(sys.executable).parent.parent
    candidates.append(exe_root / "Lib" / "site-packages")

    for c in candidates:
        try:
            if c.is_dir() and "site-packages" in c.name.lower():
                return c
        except OSError:
            continue
    return None


def heal_sra_tools_dlls(project_root: Path) -> Dict[str, Any]:
    """检查并补齐 tools/ncbi_dist/bin/sra-tools 缺失的运行时 DLL（如 libwinpthread-1.dll）。"""
    sra_dir = project_root / "tools" / "ncbi_dist" / "bin" / "sra-tools"
    actions: List[str] = []
    warnings: List[str] = []

    if not sra_dir.is_dir():
        return {
            "present": False,
            "ready": False,
            "actions": actions,
            "warnings": ["未检测到 tools/ncbi_dist/bin/sra-tools 目录（SRA 下载工具不可用）"],
        }

    dll_name = "libwinpthread-1.dll"
    target_dll = sra_dir / dll_name
    if not target_dll.is_file():
        dll_sources = [
            project_root / "tools" / "ncbi_dist" / "bin" / "tree-tools" / dll_name,
            project_root / "tools" / "_deprecated" / dll_name,
        ]
        git_which = shutil.which("git")
        if git_which:
            git_base = Path(git_which).resolve().parent.parent
            dll_sources.extend([
                git_base / "mingw64" / "bin" / dll_name,
                git_base / "usr" / "bin" / dll_name,
            ])

        copied = False
        for src in dll_sources:
            try:
                if src.is_file():
                    shutil.copy2(src, target_dll)
                    actions.append(f"已为 sra-tools 自动补齐缺失运行库: {dll_name} (来源: {src})")
                    copied = True
                    break
            except OSError as exc:
                warnings.append(f"从 {src} 复制 {dll_name} 失败: {exc}")

        if not copied and not target_dll.is_file():
            warnings.append(f"sra-tools 缺少运行库 {dll_name}，且未在本地候选目录找到备份副本")
            return {
                "present": True,
                "ready": False,
                "actions": actions,
                "warnings": warnings,
            }

    # 若存在真实大小的 prefetch.exe (>16KB)，做一次轻量版本探针核验 DLL 是否完全正常
    prefetch_exe = sra_dir / "prefetch.exe"
    probe_ok = True
    if prefetch_exe.is_file() and prefetch_exe.stat().st_size > 16384:
        try:
            res = subprocess.run(
                [str(prefetch_exe), "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if res.returncode != 0:
                probe_ok = False
                warnings.append(
                    f"sra-tools/prefetch.exe 探针返回异常退出码 {res.returncode}（可能仍缺其他运行库或存在权限限制）"
                )
        except Exception as exc:
            probe_ok = False
            warnings.append(f"sra-tools 探针执行异常: {exc}")

    return {
        "present": True,
        "ready": target_dll.is_file() and probe_ok,
        "actions": actions,
        "warnings": warnings,
    }


def heal_vendor_ete4_binding(
    project_root: Path,
    site_packages_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """检验 vendor/ete4 完整性，并将当前项目 vendor/ete4 路径写入虚拟环境 .pth 实现随处可导入。"""
    vendor_ete4 = (project_root / "vendor" / "ete4").resolve()
    ete4_init = vendor_ete4 / "ete4" / "__init__.py"
    actions: List[str] = []
    warnings: List[str] = []

    if not ete4_init.is_file():
        warnings.append(f"未检测到内置分类学模块 vendor/ete4/ete4/__init__.py ({vendor_ete4})")
        return {"ready": False, "path": str(vendor_ete4), "actions": actions, "warnings": warnings}

    sp_dir = site_packages_dir or _find_site_packages_dir()
    if sp_dir is None or not sp_dir.is_dir():
        warnings.append("未能定位当前 Python 的 site-packages 目录，跳过 ete4 .pth 自愈")
        return {"ready": True, "path": str(vendor_ete4), "actions": actions, "warnings": warnings}

    pth_file = sp_dir / "ncbi_blast_vendor.pth"
    expected_line = str(vendor_ete4)
    try:
        current = pth_file.read_text(encoding="utf-8").strip() if pth_file.is_file() else ""
        if current != expected_line:
            pth_file.write_text(expected_line + "\n", encoding="utf-8")
            actions.append(f"已更新虚拟环境扩展路径绑定 ({pth_file.name} -> {expected_line})")
            if str(vendor_ete4) not in sys.path:
                sys.path.insert(0, expected_line)
    except OSError as exc:
        warnings.append(f"写入 {pth_file} 失败: {exc}")

    # 核验预编译扩展与当前解释器 ABI 是否匹配（例如 cp313 扩展在 3.11 下无法导入）
    from ..core.ete4_runtime import build_hint, missing_compiled_modules

    missing_ext = missing_compiled_modules(vendor_ete4)
    if missing_ext:
        try:
            import ete4  # noqa: F401

            ete4_ready = True
        except Exception:
            ete4_ready = False
        if not ete4_ready:
            warnings.append(build_hint(vendor_ete4))

    return {"ready": True, "path": expected_line, "pth_file": str(pth_file), "actions": actions, "warnings": warnings}


def default_external_binary_downloader(tool_key: str, dest_path: Path) -> bool:
    """下载并提取单个缺失的外部生信二进制工具到指定目标路径。"""
    spec = EXTERNAL_BINARY_SOURCES.get(tool_key)
    if not spec:
        return False

    url = str(spec["url"])
    try:
        with tempfile.TemporaryDirectory(prefix="ncbi_tool_dl_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            dl_name = "pkg.zip" if spec.get("is_zip") else tool_key
            dl_path = tmp_root / dl_name

            from ..core.http_guard import build_safe_request, safe_urlopen

            req = build_safe_request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NCBI-BLAST-Pro"},
            )
            with safe_urlopen(req, timeout=60) as resp, dl_path.open("wb") as out_fh:
                shutil.copyfileobj(resp, out_fh)

            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if not spec.get("is_zip"):
                tmp_exe = dest_path.with_suffix(".exe.tmp")
                shutil.copy2(dl_path, tmp_exe)
                tmp_exe.replace(dest_path)
                return dest_path.is_file()

            extract_dir = tmp_root / "extracted"
            extract_dir.mkdir(parents=True, exist_ok=True)
            from .archive_guard import safe_extract_zip
            safe_extract_zip(dl_path, extract_dir)

            pattern = str(spec.get("pattern", "")).lower()
            prefer = str(spec.get("prefer", "")).lower()
            excludes = tuple(str(x).lower() for x in spec.get("exclude", ()))

            candidates: List[Path] = []
            for exe_file in extract_dir.rglob("*.exe"):
                lname = exe_file.name.lower()
                if pattern and pattern not in lname:
                    continue
                if any(ex in lname for ex in excludes):
                    continue
                candidates.append(exe_file)

            if not candidates:
                return False

            chosen = candidates[0]
            if prefer:
                for cand in candidates:
                    if prefer in cand.name.lower():
                        chosen = cand
                        break

            tmp_exe = dest_path.with_suffix(".exe.tmp")
            shutil.copy2(chosen, tmp_exe)
            tmp_exe.replace(dest_path)
            return dest_path.is_file()
    except Exception:
        return False


def heal_phylogeny_and_alignment_binaries(
    project_root: Path,
    auto_download: bool = True,
    downloader: Optional[Callable[[str, Path], bool]] = None,
) -> Dict[str, Any]:
    """检查并补齐进化树与多序列比对外部二进制工具（FastTree, muscle, mafft, iqtree, mb）。"""
    actions: List[str] = []
    warnings: List[str] = []
    tree_tools_dir = project_root / "tools" / "ncbi_dist" / "bin" / "tree-tools"

    # 1. 本地 tree-tools -> workbench/bin 与 vendor/fasttree 镜像复制自愈
    local_mirrors = [
        (tree_tools_dir / "FastTree.exe", project_root / "src" / "workbench" / "bin" / "FastTree.exe", "src/workbench/bin/FastTree.exe"),
        (tree_tools_dir / "FastTree.exe", project_root / "vendor" / "fasttree" / "FastTree.exe", "vendor/fasttree/FastTree.exe"),
        (tree_tools_dir / "muscle.exe", project_root / "src" / "workbench" / "bin" / "muscle.exe", "src/workbench/bin/muscle.exe"),
    ]
    for src_bin, dst_bin, rel_label in local_mirrors:
        if not dst_bin.is_file() and src_bin.is_file():
            dst_bin.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_bin, dst_bin)
            actions.append(f"已自动补齐 {rel_label}")

    # 2. 核验全部 5 项外部核心计算二进制
    required_binaries = [
        ("FastTree.exe", project_root / "src" / "workbench" / "bin" / "FastTree.exe"),
        ("muscle.exe", project_root / "src" / "workbench" / "bin" / "muscle.exe"),
        ("mafft.exe", project_root / "src" / "workbench" / "bin" / "mafft.exe"),
        ("iqtree.exe", project_root / "vendor" / "iqtree3" / "iqtree.exe"),
        ("mb.exe", project_root / "vendor" / "MrBayes" / "mb.exe"),
    ]

    dl_fn = downloader or default_external_binary_downloader
    missing: List[str] = []

    for tool_key, target_path in required_binaries:
        if target_path.is_file():
            continue

        repaired = False
        if auto_download and tool_key in EXTERNAL_BINARY_SOURCES:
            if dl_fn(tool_key, target_path):
                actions.append(f"已下载并补齐缺失二进制工具: {target_path.relative_to(project_root).as_posix()}")
                repaired = True

        if not repaired:
            missing.append(tool_key)
            warnings.append(
                f"缺少外部计算工具 {tool_key} ({target_path.relative_to(project_root).as_posix()})，"
                "如需修复可运行: powershell -ExecutionPolicy Bypass -File scripts/download_externals.ps1"
            )

    return {
        "ready": len(missing) == 0,
        "missing": missing,
        "actions": actions,
        "warnings": warnings,
    }


def _find_blast_bin_dir(project_root: Path, configured_dir: str = "") -> Optional[Path]:
    """定位包含 blastn(.exe) 的目录。"""
    exe_name = "blastn.exe" if os.name == "nt" else "blastn"
    candidates: List[Path] = []
    if configured_dir:
        candidates.append(Path(configured_dir))

    candidates.extend([
        project_root / "tools" / "ncbi_dist" / "bin",
        project_root / "vendor" / "blast" / "bin",
        project_root / "vendor" / "ncbi-blast" / "bin",
    ])

    for drive in ("C:", "D:", "E:", "F:"):
        for pattern in (
            f"{drive}\\Program Files\\NCBI\\blast-*\\bin",
            f"{drive}\\NCBI\\blast-*\\bin",
        ):
            for match in sorted(glob.glob(pattern), reverse=True):
                candidates.append(Path(match))

    which_blast = shutil.which("blastn")
    if which_blast:
        candidates.append(Path(which_blast).resolve().parent)

    for cand in candidates:
        try:
            if (cand / exe_name).is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _find_git_executable(project_root: Path, configured_path: str = "") -> Optional[Path]:
    """定位 git(.exe) 可执行文件。"""
    exe_name = "git.exe" if os.name == "nt" else "git"
    candidates: List[Path] = []
    if configured_path:
        cfg_p = Path(configured_path)
        candidates.append(cfg_p / exe_name if cfg_p.is_dir() else cfg_p)

    candidates.extend([
        project_root / "tools" / "git" / "cmd" / exe_name,
        project_root / "tools" / "git" / "bin" / exe_name,
        project_root / "tools" / "MinGit" / "cmd" / exe_name,
        project_root / "tools" / "portable-git" / "cmd" / exe_name,
        Path(r"C:\Program Files\Git\cmd\git.exe"),
        Path(r"C:\Program Files\Git\bin\git.exe"),
        Path(r"D:\Program Files\Git\cmd\git.exe"),
        Path(r"C:\Program Files (x86)\Git\cmd\git.exe"),
    ])
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(Path(local_appdata) / "Programs" / "Git" / "cmd" / exe_name)

    which_git = shutil.which("git")
    if which_git:
        candidates.append(Path(which_git))

    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def detect_and_persist_blast_and_git(
    project_root: Path,
    config_path: Optional[Path] = None,
    persist: bool = True,
) -> Dict[str, Any]:
    """探测本地 BLAST+ 与 Git 并同步注入 PATH，必要时安全持久回写 config.json。"""
    cfg_file = config_path or (project_root / "config.json")
    cfg_data: Dict[str, Any] = {}
    if cfg_file.is_file():
        try:
            cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if not isinstance(cfg_data, dict):
                cfg_data = {}
        except Exception:
            cfg_data = {}

    cur_blast_cfg = str(cfg_data.get("blast_bin_path") or "").strip()
    cur_git_cfg = str(cfg_data.get("git_bin_path") or "").strip()

    blast_dir = _find_blast_bin_dir(project_root, cur_blast_cfg)
    git_exe = _find_git_executable(project_root, cur_git_cfg)

    actions: List[str] = []
    warnings: List[str] = []
    cfg_dirty = False

    if blast_dir:
        b_str = str(blast_dir)
        if b_str not in os.environ.get("PATH", ""):
            os.environ["PATH"] = b_str + os.pathsep + os.environ.get("PATH", "")
        if persist and (not cur_blast_cfg or not Path(cur_blast_cfg).exists()):
            cfg_data["blast_bin_path"] = b_str
            cfg_dirty = True
            actions.append(f"已自动定位并持久化 BLAST+ 路径到 config.json: {b_str}")
    else:
        warnings.append(
            "未在系统 PATH 或常用磁盘目录检测到 BLAST+ (blastn)，"
            "建议安装 NCBI BLAST+ 或在 config.json 配置 blast_bin_path"
        )

    if git_exe:
        g_dir = str(git_exe.parent)
        g_str = str(git_exe)
        if g_dir not in os.environ.get("PATH", ""):
            os.environ["PATH"] = g_dir + os.pathsep + os.environ.get("PATH", "")
        if persist and (not cur_git_cfg or not Path(cur_git_cfg).exists()):
            cfg_data["git_bin_path"] = g_str
            cfg_dirty = True
            actions.append(f"已自动定位并持久化 Git 路径到 config.json: {g_str}")
    else:
        warnings.append(
            "未检测到 Git 命令行工具（软件在线更新不可用），"
            "可安装 Git for Windows 或解压便携版到 tools/git 目录"
        )

    if cfg_dirty and cfg_file.parent.exists():
        tmp_cfg = cfg_file.with_suffix(".json.tmp")
        tmp_cfg.write_text(json.dumps(cfg_data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_cfg.replace(cfg_file)

    return {
        "blast_ready": blast_dir is not None,
        "blast_bin_path": str(blast_dir) if blast_dir else "",
        "git_ready": git_exe is not None,
        "git_bin_path": str(git_exe) if git_exe else "",
        "actions": actions,
        "warnings": warnings,
    }


_WSL_HELP_MARKERS = (
    "microsoft",
    "wsl.exe",
    "用法:",
    "usage:",
    "版权所有",
    "copyright",
    "argument",
    "options",
    "选项",
    "--install",
    "--list",
    "--distribution",
    "--status",
    "--help",
    "--inbox",
    "--no-launch",
    "--web-download",
    "windows subsystem for linux",
    "windows 子系统",
)


def _parse_wsl_distro_list(stdout_bytes: bytes, returncode: int) -> List[str]:
    """仅当 wsl -l -q 成功退出时提取真实发行版名称，过滤未安装时打印的帮助文案。"""
    if returncode != 0 or not stdout_bytes:
        return []
    if b"\x00" in stdout_bytes:
        raw = stdout_bytes.decode("utf-16-le", errors="ignore").replace("\x00", "")
    else:
        raw = stdout_bytes.decode("utf-8", errors="ignore")
    raw = raw.lstrip("\ufeff")
    if not raw.strip():
        return []
    distros: List[str] = []
    for line in raw.splitlines():
        clean = line.strip()
        if not clean:
            continue
        lower = clean.lower()
        if any(marker in lower for marker in _WSL_HELP_MARKERS):
            return []
        distros.append(clean)
    return distros


def inspect_wsl_and_gpu_capabilities() -> Dict[str, Any]:
    """非阻塞探测可选 WSL 生信工具链与 PyTorch/CUDA GPU 加速能力。"""
    wsl_available = False
    wsl_distros: List[str] = []
    wsl_tools: Dict[str, bool] = {}
    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    if shutil.which("wsl"):
        try:
            r = subprocess.run(
                ["wsl", "-l", "-q"],
                capture_output=True,
                timeout=4,
                creationflags=win_flags,
            )
            wsl_distros = _parse_wsl_distro_list(r.stdout, r.returncode)
            if wsl_distros:
                wsl_available = True
                target_distro = "Ubuntu" if "Ubuntu" in wsl_distros else wsl_distros[0]
                probe_list = [
                    "mafft",
                    "fastp",
                    "unicycler",
                    "minimap2",
                    "racon",
                    "samtools",
                    "pharokka.py",
                    "phold",
                    "checkv",
                    "prodigal-gv",
                    "hmmsearch",
                    "diamond",
                ]
                shell_cmd = " ; ".join(
                    f"echo {name}=$(which {name} >/dev/null 2>&1 && echo 1 || echo 0)"
                    for name in probe_list
                )
                shell_cmd += " ; echo iqtree3=$(test -x /opt/iqtree3/iqtree-3.1.1-Linux-intel/bin/iqtree3 && echo 1 || echo 0)"
                wr = subprocess.run(
                    ["wsl", "-d", target_distro, "-u", "root", "bash", "-c", shell_cmd],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=5,
                    creationflags=win_flags,
                )
                if wr.returncode == 0:
                    for line in wr.stdout.splitlines():
                        if "=" in line:
                            k, v = line.split("=", 1)
                            wsl_tools[k.strip()] = v.strip() == "1"
        except Exception as exc:
            logger.debug("探测 WSL 生物信息工具状态失败: %s", exc)

    torch_installed = False
    cuda_available = False
    gpu_name = ""
    try:
        import importlib
        import importlib.util

        if importlib.util.find_spec("torch") is not None:
            torch_mod = importlib.import_module("torch")
            torch_installed = True
            cuda_available = bool(hasattr(torch_mod, "cuda") and torch_mod.cuda.is_available())
            if cuda_available:
                gpu_name = str(torch_mod.cuda.get_device_name(0))
    except Exception as exc:
        logger.debug("探测 PyTorch GPU 环境失败: %s", exc)

    return {
        "wsl_available": wsl_available,
        "wsl_distros": wsl_distros,
        "wsl_tools": wsl_tools,
        "torch_installed": torch_installed,
        "cuda_available": cuda_available,
        "gpu_name": gpu_name,
    }


CHECKV_WSL_TOOLCHAIN: tuple[str, ...] = ("checkv", "prodigal-gv", "hmmsearch", "diamond")


def format_wsl_capability_notices(wsl_tools: Dict[str, bool]) -> List[str]:
    """根据 WSL 工具探测结果生成缺失提示，并单列 CheckV 质控工具链影响与补齐入口。"""
    if not wsl_tools:
        return []
    missing = [name for name, ready in wsl_tools.items() if not ready]
    if not missing:
        return []

    notices: List[str] = [f"WSL 缺失生信工具: {', '.join(missing)}"]
    missing_checkv = [name for name in CHECKV_WSL_TOOLCHAIN if wsl_tools.get(name) is False]
    if missing_checkv:
        notices.append(
            f"CheckV 噬菌体质控工具链不完整（缺少: {', '.join(missing_checkv)}），"
            "仅部署 CheckV 数据库无法运行质控；可在 WSL 中执行 "
            "bash scripts/setup_assembly_env.sh --skip-db 补齐。"
        )
    return notices


NGCS_PROBE_MARKER = "NGCS_CXX_ENGINE_PROBE_OK"


def _is_elf_binary(path: Path) -> bool:
    """通过 ELF 魔数判断二进制文件是否为 Linux ELF 产物。"""
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def _filter_probe_noise(text: str) -> str:
    """过滤 Windows WSL 在 stderr 输出的 localhost 代理噪音行，保留真实动态库/执行错误。"""
    if not text:
        return ""
    keep: List[str] = []
    for ln in text.splitlines():
        compact = re.sub(r"\s+", "", ln).lower()
        if "wsl:" in compact and "localhost" in compact:
            continue
        if "\ufffd" in ln and ("wsl" in compact or "localhost" in compact):
            continue
        keep.append(ln)
    return "\n".join(keep).strip()


def ngcs_build_meta_path(binary_path: Path) -> Path:
    """返回 NGCS C++20 二进制对应的构建元数据路径。"""
    return binary_path.parent / f"{binary_path.name}.meta.json"


def compute_ngcs_sources_fingerprint(sources: Sequence[Path]) -> str:
    """计算规范化换行符后的全部核心源码/头文件 SHA-256 指纹，避免 CRLF 与时间戳漂移。"""
    hasher = hashlib.sha256()
    for src in sorted(sources, key=lambda p: p.name):
        try:
            raw = src.read_bytes()
        except OSError:
            continue
        normalized = raw.replace(b"\r\n", b"\n")
        hasher.update(src.name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(str(len(normalized)).encode("ascii"))
        hasher.update(b"\x00")
        hasher.update(normalized)
    return hasher.hexdigest()


def read_ngcs_build_meta(binary_path: Path) -> Optional[Dict[str, Any]]:
    """安全读取并校验 NGCS 二进制构建元数据 JSON。"""
    meta_path = ngcs_build_meta_path(binary_path)
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def probe_ngcs_native_binary(
    binary_path: Path,
    *,
    require_modern_probe: bool = True,
    timeout: int = 10,
) -> Tuple[bool, str]:
    """探测 NGCS C++20 二进制在当前系统/WSL 环境下的可执行性与动态库 ABI 兼容性。"""
    if not binary_path.is_file():
        return False, "二进制文件不存在"

    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    is_win_elf = os.name == "nt" and (binary_path.suffix.lower() != ".exe" or _is_elf_binary(binary_path))
    if is_win_elf:
        from ..core.wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available

        if not wsl_is_available():
            return False, "WSL 不可用"
        cmd = ["wsl", "-d", wsl_get_best_distro(), to_wsl_path(str(binary_path)), "--probe"]
    else:
        cmd = [str(binary_path), "--probe"]

    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=win_flags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"探活执行异常: {exc}"

    stdout_txt = res.stdout or ""
    stderr_txt = _filter_probe_noise(res.stderr or "")
    if res.returncode == 0 and NGCS_PROBE_MARKER in stdout_txt:
        return True, ""

    stderr_lower = stderr_txt.lower()
    fatal_markers = (
        "glibc_",
        "glibcxx_",
        "cannot execute",
        "exec format",
        "not found",
        "illegal instruction",
        "no such file or directory",
    )
    if (
        not require_modern_probe
        and res.returncode == 1
        and "usage:" in stderr_lower
        and not any(tok in stderr_lower for tok in fatal_markers)
    ):
        return True, ""

    detail = stderr_txt or stdout_txt.strip() or f"rc={res.returncode}"
    summary = detail.splitlines()[-1][:200] if detail else f"rc={res.returncode}"
    return False, summary


def _find_ready_ngcs_binary(
    project_root: Path,
    sources: tuple[Path, ...],
    *,
    probe_binary: bool = False,
) -> Tuple[Optional[Path], bool, str]:
    """定位新鲜且可执行的 NGCS 二进制，返回 (路径, 是否需 --force 重编, 原因说明)。"""
    runtime_dir = project_root / "tools" / "runtime" / "ngcs"
    names = ("ngcs_cxx_engine.exe", "ngcs_cxx_engine") if os.name == "nt" else ("ngcs_cxx_engine",)
    latest_src_mtime = max(src.stat().st_mtime for src in sources)
    expected_fp = compute_ngcs_sources_fingerprint(sources)
    need_force = False
    last_reason = "未检测到 NGCS C++20 核心二进制"

    for fname in names:
        cand = runtime_dir / fname
        try:
            if not cand.is_file() or cand.stat().st_size <= 0:
                continue
            if os.name == "nt" and (cand.suffix.lower() != ".exe" or _is_elf_binary(cand)):
                from ..core.wsl_runtime import wsl_is_available

                if not wsl_is_available():
                    last_reason = "检测到 Linux ELF 核心，但当前系统无可用 WSL"
                    continue

            meta = read_ngcs_build_meta(cand)
            recorded_fp = str(meta.get("source_sha256") or "").strip() if meta is not None else ""
            if recorded_fp:
                if recorded_fp != expected_fp:
                    last_reason = "源码指纹已变更"
                    continue
            elif cand.stat().st_mtime < latest_src_mtime:
                last_reason = "二进制旧于源码"
                continue

            if probe_binary:
                ok, err = probe_ngcs_native_binary(cand, require_modern_probe=True)
                if not ok:
                    need_force = True
                    last_reason = f"二进制在当前环境无法执行({err})"
                    continue
            return cand.resolve(), False, ""
        except OSError:
            continue
    return None, need_force, last_reason


def _find_up_to_date_ngcs_binary(project_root: Path, sources: tuple[Path, ...]) -> Optional[Path]:
    """定位不旧于源码且在当前平台可执行的 NGCS C++20 短读长核心二进制（保持兼容签名）。"""
    path, _need_force, _reason = _find_ready_ngcs_binary(project_root, sources, probe_binary=False)
    return path


def _find_packed_ngcs_binary(project_root: Path) -> Optional[Path]:
    """在无源码的打包分发目录中定位随包分发的 NGCS 二进制。"""
    candidate_dirs: List[Path] = [
        project_root / "tools" / "runtime" / "ngcs",
        project_root / "resources" / "tools" / "runtime" / "ngcs",
    ]
    env_res = os.environ.get("BIOSTATION_RESOURCES_DIR", "").strip()
    if env_res:
        candidate_dirs.append(Path(env_res) / "tools" / "runtime" / "ngcs")
    names = ("ngcs_cxx_engine.exe", "ngcs_cxx_engine") if os.name == "nt" else ("ngcs_cxx_engine",)
    for base_dir in candidate_dirs:
        for fname in names:
            cand = base_dir / fname
            try:
                if cand.is_file() and cand.stat().st_size > 0:
                    return cand.resolve()
            except OSError:
                continue
    return None


def _collect_ngcs_native_sources(native_dir: Path) -> tuple[Path, ...]:
    """收集 NGCS C++20 核心全部源码与头文件（排除 test_*.cpp），以入口源文件存在作为就绪前提。"""
    entry = native_dir / "ngcs_unitig_engine.cpp"
    if not entry.is_file():
        return ()
    collected: List[Path] = []
    for pattern in ("*.hpp", "*.h", "*.cpp"):
        for path in sorted(native_dir.glob(pattern)):
            if not path.is_file():
                continue
            if path.suffix == ".cpp" and path.name.startswith("test_"):
                continue
            collected.append(path)
    return tuple(collected)


def heal_ngcs_native_engine(
    project_root: Path,
    *,
    auto_build: bool = True,
    timeout: int = 180,
    probe_binary: bool = False,
) -> Dict[str, Any]:
    """检测内置 NGCS C++20 短读长核心是否就绪；缺失、指纹过期或 ABI 不兼容时按需重编（失败仅告警不阻塞启动）。"""
    native_dir = project_root / "src" / "assembly" / "ngcs" / "native"
    sources = _collect_ngcs_native_sources(native_dir)
    if not sources:
        packed = _find_packed_ngcs_binary(project_root)
        if packed is None:
            return {
                "present": False,
                "ready": False,
                "binary_path": "",
                "actions": [],
                "warnings": [],
            }
        if probe_binary:
            ok, err = probe_ngcs_native_binary(packed, require_modern_probe=False)
            if not ok:
                return {
                    "present": True,
                    "ready": False,
                    "binary_path": "",
                    "actions": [],
                    "warnings": [
                        f"随包 NGCS C++20 核心在当前环境无法执行（将回退内置 Python 引擎）: {err}"
                    ],
                }
        return {
            "present": True,
            "ready": True,
            "binary_path": str(packed),
            "actions": [],
            "warnings": [],
        }

    existing, need_force, reason = _find_ready_ngcs_binary(
        project_root, sources, probe_binary=probe_binary
    )
    if existing is not None:
        return {
            "present": True,
            "ready": True,
            "binary_path": str(existing),
            "actions": [],
            "warnings": [],
        }

    actions: List[str] = []
    warnings: List[str] = []
    if not auto_build:
        warnings.append(
            f"未检测到可用且最新的 NGCS C++20 短读长核心（原因: {reason}；将自动回退内置 Python 引擎，可运行 python scripts/build_ngcs_native.py 启用加速）"
        )
        return {
            "present": True,
            "ready": False,
            "binary_path": "",
            "actions": actions,
            "warnings": warnings,
        }

    build_script = project_root / "scripts" / "build_ngcs_native.py"
    if not build_script.is_file():
        warnings.append(
            "未找到 scripts/build_ngcs_native.py，跳过 NGCS C++20 短读长核心构建（短读长将自动回退内置 Python 引擎）"
        )
        return {
            "present": True,
            "ready": False,
            "binary_path": "",
            "actions": actions,
            "warnings": warnings,
        }

    cmd = [sys.executable, str(build_script)]
    if need_force:
        cmd.append("--force")
    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            cmd,
            cwd=str(project_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=win_flags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        warnings.append(
            f"自动构建 NGCS C++20 短读长核心异常（不阻塞启动，短读长将回退内置 Python 引擎；"
            f"可稍后手动运行 python scripts/build_ngcs_native.py）: {exc}"
        )
        return {
            "present": True,
            "ready": False,
            "binary_path": "",
            "actions": actions,
            "warnings": warnings,
        }

    if res.returncode == 0:
        rebuilt, _post_force, post_reason = _find_ready_ngcs_binary(
            project_root, sources, probe_binary=probe_binary
        )
        if rebuilt is not None:
            actions.append(f"已自动构建内置 NGCS C++20 短读长核心: {rebuilt}")
            return {
                "present": True,
                "ready": True,
                "binary_path": str(rebuilt),
                "actions": actions,
                "warnings": warnings,
            }
        reason = post_reason or reason

    raw_detail = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
    summary = raw_detail.splitlines()[-1][:200] if raw_detail else f"rc={res.returncode}"
    warnings.append(
        f"未完成 NGCS C++20 短读长核心自动构建（原因: {reason}；不阻塞启动，短读长将回退内置 Python 引擎；"
        f"可手动运行 python scripts/build_ngcs_native.py）: {summary}"
    )
    return {
        "present": True,
        "ready": False,
        "binary_path": "",
        "actions": actions,
        "warnings": warnings,
    }

