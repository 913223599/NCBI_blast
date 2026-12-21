"""
环境检查模块
用于在程序启动前检查必要的依赖和环境配置
"""

import os
import platform
import sys
from pathlib import Path
from typing import List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)


def check_wslg_gui_compat(
    platform_name: Optional[str] = None,
    windows_build: Optional[int] = None,
    program_files: Optional[str] = None,
    user_profile: Optional[str] = None,
) -> Optional[str]:
    """检测 Windows 10 上 WSLg 未关闭的情况，返回可打印的告警文案。

    WSL 3.x 自带 WSLg（Linux GUI），其远程桌面客户端在 Windows 10 上会因
    ActiveX（rdclientax.dll）加载失败而弹出「远程桌面 / RemoteApp」错误。
    在 .wslconfig 的 [wsl2] 段设置 guiApplications=false 即可关闭；Windows 11 不受影响。
    """
    effective_platform = platform_name if platform_name is not None else os.name
    if effective_platform != "nt":
        return None

    build = windows_build
    if build is None:
        if os.name != "nt":
            return None
        build = sys.getwindowsversion().build
    if build >= 22000:
        return None

    program_files_dir = Path(program_files or os.environ.get("ProgramFiles") or r"C:\Program Files")
    if not (program_files_dir / "WSL" / "wslg.exe").is_file():
        return None

    home_dir = Path(user_profile or os.environ.get("USERPROFILE") or str(Path.home()))
    config_path = home_dir / ".wslconfig"
    gui_disabled = False
    if config_path.is_file():
        try:
            raw = config_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            raw = ""
        normalized = raw.replace(" ", "").replace("\t", "").lower()
        gui_disabled = "guiapplications=false" in normalized

    if gui_disabled:
        return None

    return (
        "检测到 Windows 10 已安装带 WSLg 的 WSL，但 "
        f"{config_path} 未设置 guiApplications=false："
        "WSL 启动时会尝试拉起远程桌面客户端并弹出「远程桌面 / RemoteApp」错误。"
        "Windows 10 不支持 WSLg，请在 .wslconfig 的 [wsl2] 段加入 guiApplications=false "
        "后执行 wsl --shutdown。"
    )


class EnvironmentChecker:
    """环境检查器"""
    
    def __init__(self):
        self.checks: List[str] = []
        self.errors: List[str] = []
        self.warnings: List[str] = []
    
    def check_python_version(self) -> bool:
        """检查Python版本"""
        min_version = (3, 8)
        current_version = sys.version_info[:2]
        
        if current_version < min_version:
            self.errors.append(
                f"Python版本过低。需要Python {min_version[0]}.{min_version[1]}+，"
                f"当前版本: {sys.version_info.major}.{sys.version_info.minor}"
            )
            return False
        else:
            self.checks.append(f"Python版本: {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
            return True
    
    def check_blast_executables(self) -> bool:
        """检查BLAST可执行文件是否存在（支持系统 PATH 与 config.json / 自动探测路径）"""
        import json
        import shutil
        from pathlib import Path

        search_path = os.environ.get("PATH", "")
        project_root = Path(__file__).resolve().parent.parent.parent
        try:
            cfg_file = project_root / "config.json"
            configured_dir = ""
            if cfg_file.is_file():
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                if isinstance(cfg, dict):
                    configured_dir = str(cfg.get("blast_bin_path") or "").strip()
            from .bio_tools_healer import _find_blast_bin_dir

            detected_dir = _find_blast_bin_dir(project_root, configured_dir)
            if detected_dir:
                d_str = str(detected_dir)
                if d_str not in search_path:
                    search_path = d_str + os.pathsep + search_path
        except Exception as exc:
            logger.debug("通过 ToolConfig 补充 BLAST PATH 失败: %s", exc)

        blast_commands = ['blastn', 'blastp', 'blastx', 'tblastn', 'makeblastdb']
        found_commands = [cmd for cmd in blast_commands if shutil.which(cmd, path=search_path)]
        
        if found_commands:
            self.checks.append(f"找到BLAST命令: {', '.join(found_commands)}")
            return True
        else:
            self.warnings.append("未找到BLAST命令。如果需要本地BLAST功能，请安装BLAST+套件")
            return True  # 不是错误，只是警告
    
    def check_required_modules(self) -> bool:
        """检查必要的Python模块（基于 dependency_manifest 与 find_spec，避免重型导入阻塞）"""
        from .dependency_manifest import (
            CORE_STARTUP_MAP,
            MODULE_IMPORT_MAP,
            is_module_available,
        )

        missing_modules = [
            pkg_name
            for pkg_name, import_spec in MODULE_IMPORT_MAP.items()
            if not is_module_available(import_spec)
        ]
        core_missing = [pkg for pkg in missing_modules if pkg in CORE_STARTUP_MAP]
        feature_missing = [pkg for pkg in missing_modules if pkg not in CORE_STARTUP_MAP]

        if core_missing:
            self.errors.append(f"缺少必要的核心Python模块: {', '.join(core_missing)}")
            if feature_missing:
                self.warnings.append(f"缺少部分功能扩展Python模块: {', '.join(feature_missing)}")
            return False

        if feature_missing:
            self.warnings.append(f"缺少部分功能扩展Python模块（相关扩展特性将降级）: {', '.join(feature_missing)}")

        preview = ", ".join(list(MODULE_IMPORT_MAP.keys())[:5])
        self.checks.append(
            f"必要的Python核心模块已安装: {preview}... (共审计 {len(MODULE_IMPORT_MAP)} 项)"
        )
        return True
    
    def check_system_dependencies(self) -> bool:
        """检查系统依赖"""
        self.checks.append(f"系统: {platform.system()} {platform.release()}")
        return True
    
    def check_disk_space(self, path: Optional[str] = None, required_space_gb: float = 1.0) -> bool:
        """检查磁盘空间"""
        if path is None:
            path = os.getcwd()
        
        try:
            import shutil
            total, used, free = shutil.disk_usage(path)
            free_gb = free / (1024**3)
            
            if free_gb < required_space_gb:
                self.errors.append(f"磁盘空间不足。需要至少{required_space_gb}GB，当前可用{free_gb:.2f}GB")
                return False
            else:
                self.checks.append(f"磁盘空间充足: {free_gb:.2f}GB可用")
                return True
        except Exception as exc:
            self.warnings.append(f"无法检查磁盘空间: {exc}")
            return True  # 不是致命错误
    
    def check_electron_shell(self) -> bool:
        """检查 Electron 主进程入口是否存在"""
        electron_main = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            'electron-shell', 'main.js'
        )
        if os.path.exists(electron_main):
            self.checks.append("Electron 主进程入口已就绪")
            return True
        else:
            self.warnings.append(f"未找到 Electron 入口: {electron_main}")
            return True  # 不是致命错误

    def check_headless_browser(self) -> bool:
        """检查无头浏览器配置与 Chromium/系统浏览器可用性"""
        try:
            from .headless_browser_manager import inspect_headless_browser

            rep = inspect_headless_browser(probe_launch=False)
            if not rep.get("enabled", True):
                self.checks.append("无头浏览器检查已按配置跳过 (enabled=false)")
                return True
            if rep.get("ready"):
                mode = rep.get("mode", "playwright_chromium")
                ver = rep.get("expected_version") or rep.get("playwright_version") or ""
                suffix = f" ({ver})" if ver else ""
                self.checks.append(f"无头浏览器已就绪: {mode}{suffix}")
                return True
            issue_msgs = [str(item.get("message") or "") for item in rep.get("issues", []) if item.get("message")]
            detail = "; ".join(issue_msgs) if issue_msgs else "未检测到可用 Playwright Chromium 内核"
            self.warnings.append(f"无头浏览器未完全就绪（可通过自修复自动补齐）: {detail}")
            return True
        except Exception as exc:
            self.warnings.append(f"无头浏览器检查异常: {exc}")
            return True
    
    def check_bio_tools(self) -> bool:
        """检查附属生信二进制工具、SRA 运行库 DLL、vendor/ete4 与 Git 就绪状态"""
        from pathlib import Path
        project_root = Path(__file__).resolve().parent.parent.parent
        try:
            from .bio_tools_healer import (
                detect_and_persist_blast_and_git,
                heal_ngcs_native_engine,
                heal_phylogeny_and_alignment_binaries,
                heal_sra_tools_dlls,
                heal_vendor_ete4_binding,
            )

            sra_res = heal_sra_tools_dlls(project_root)
            if sra_res.get("ready"):
                self.checks.append("SRA-Tools 可执行文件与 libwinpthread-1.dll 运行库就绪")
            elif sra_res.get("present"):
                self.warnings.extend(sra_res.get("warnings", ["SRA-Tools 运行库未就绪"]))

            ete_res = heal_vendor_ete4_binding(project_root)
            if ete_res.get("ready"):
                self.checks.append("内置分类学模块 vendor/ete4 路径绑定就绪")
            else:
                self.warnings.extend(ete_res.get("warnings", ["vendor/ete4 模块缺失"]))

            bio_res = heal_phylogeny_and_alignment_binaries(project_root, auto_download=False)
            if bio_res.get("ready"):
                self.checks.append("进化树与比对二进制工具就绪 (FastTree, muscle, mafft, iqtree, mb)")
            else:
                self.warnings.append(f"部分外部生信工具缺失: {', '.join(bio_res.get('missing', []))}")

            ngcs_res = heal_ngcs_native_engine(project_root, auto_build=False)
            if ngcs_res.get("ready"):
                self.checks.append("内置 NGCS C++20 短读长核心已就绪")
            elif ngcs_res.get("present"):
                self.warnings.extend(ngcs_res.get("warnings", []))

            tool_res = detect_and_persist_blast_and_git(project_root, persist=False)
            if tool_res.get("git_ready"):
                self.checks.append(f"Git 命令行工具就绪: {tool_res.get('git_bin_path')}")
            else:
                self.warnings.append("未检测到 Git 命令行工具（软件在线更新不可用）")
            return True
        except Exception as exc:
            self.warnings.append(f"外部生信工具检查异常: {exc}")
            return True

    def check_wsl_gui_compat(self) -> bool:
        """检查 Windows 10 上 WSLg 是否已关闭（避免启动时弹出远程桌面错误）"""
        try:
            warning = check_wslg_gui_compat()
        except Exception as exc:
            self.warnings.append(f"WSL GUI 兼容性检查异常: {exc}")
            return True
        if warning:
            self.warnings.append(warning)
        return True

    def check_all(self) -> Tuple[bool, List[str], List[str]]:
        """执行所有检查"""
        self.errors = []
        self.warnings = []
        self.checks = []
        
        results = [
            self.check_python_version(),
            self.check_blast_executables(),
            self.check_required_modules(),
            self.check_system_dependencies(),
            self.check_disk_space(),
            self.check_electron_shell(),
            self.check_headless_browser(),
            self.check_bio_tools(),
            self.check_wsl_gui_compat(),
        ]
        
        overall_success = all(results) and len(self.errors) == 0
        return overall_success, self.errors, self.warnings
    
    def print_report(self) -> bool:
        """打印检查报告"""
        success, errors, warnings = self.check_all()
        
        print("=" * 50)
        print("环境检查报告")
        print("=" * 50)
        
        print("\n检查项目:")
        for check in self.checks:
            print(f"  [OK] {check}")
        
        if warnings:
            print("\n警告:")
            for warning in warnings:
                print(f"  [!] {warning}")
        
        if errors:
            print("\n错误:")
            for error in errors:
                print(f"  [X] {error}")
        
        print("\n" + "=" * 50)
        if success:
            print("环境检查通过！程序可以正常启动。")
        else:
            print("环境检查失败！请解决以下问题后重试。")
        print("=" * 50)
        
        return success


def check_environment() -> bool:
    """检查运行环境是否完整"""
    checker = EnvironmentChecker()
    return checker.print_report()


if __name__ == "__main__":
    check_environment()