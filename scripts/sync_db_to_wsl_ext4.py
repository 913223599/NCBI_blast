# -*- coding: utf-8 -*-
"""
可选 WSL ext4 数据库增量同步工具。

将 Windows 侧完整的 Pharokka / Phold 数据库按需同步至 WSL 原生 ext4 缓存目录
（默认 /opt/ncbi_db/<db_name>），并写入标记指纹供 WSLManager.resolve_wsl_db_dir
在运行期校验一致性；Windows 源目录始终保留为唯一真源与更新落点。
"""
from __future__ import annotations

import argparse
import base64
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.assembly.env.wsl_manager import WSLManager  # noqa: E402
from src.core.bio_db_markers import (  # noqa: E402
    PHAROKKA_DB_MARKERS,
    PHOLD_DB_MARKERS,
    SYNC_FINGERPRINT_FILENAME,
    compute_db_marker_fingerprint,
    find_missing_markers,
    get_wsl_db_cache_root,
)
from src.workbench.models.tool_config import ToolConfig  # noqa: E402

_DB_SPECS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "pharokka": ("pharokka_db", PHAROKKA_DB_MARKERS),
    "phold": ("phold_db", PHOLD_DB_MARKERS),
}


def _run_wsl_script_sync(script: str, distro: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    """在 WSL root bash 中通过 Base64 执行脚本（UTF-8 安全）。"""
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return subprocess.run(
        ["wsl", "-d", distro, "-u", "root", "bash", "-lc", f"echo {encoded} | base64 -d | bash"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=timeout,
    )


def _probe_wsl_target_status(
    distro: str,
    target_dir: str,
    markers: Tuple[str, ...],
) -> Dict[str, str]:
    """查询 WSL ext4 缓存目录的就绪状态与已记录指纹。"""
    markers_lit = " ".join(shlex.quote(m) for m in markers)
    script = (
        f"DST={shlex.quote(target_dir)}\n"
        f"FP_FILE={shlex.quote(SYNC_FINGERPRINT_FILENAME)}\n"
        'if [ ! -d "$DST" ] || [ -L "$DST" ]; then echo "EXISTS=0"; exit 0; fi\n'
        'echo "EXISTS=1"\n'
        "MISS=0\n"
        f"for m in {markers_lit}; do\n"
        '  if [ ! -e "$DST/$m" ]; then MISS=$((MISS + 1)); fi\n'
        "done\n"
        'echo "MISSING=$MISS"\n'
        'FP=""\n'
        'if [ -f "$DST/$FP_FILE" ]; then FP=$(tr -d "[:space:]" < "$DST/$FP_FILE"); fi\n'
        'echo "FP=$FP"\n'
        'SIZE=$(du -sh "$DST" 2>/dev/null | awk "{print \\$1}")\n'
        'echo "SIZE=$SIZE"\n'
    )
    res = _run_wsl_script_sync(script, distro=distro, timeout=15.0)
    info: Dict[str, str] = {"exists": "0", "missing": "unknown", "fp": "", "size": "-"}
    if res.returncode != 0:
        info["error"] = (res.stderr or res.stdout or "").strip()
        return info
    for line in (res.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip().lower()] = v.strip()
    return info


def _probe_wsl_disk_and_src_gb(
    distro: str,
    wsl_src_dir: str,
    cache_root: str,
) -> Tuple[Optional[int], Optional[int]]:
    """探测 WSL ext4 缓存根目录可用空间(GB)与源目录估算大小(GB)。"""
    script = (
        "set -e\n"
        f"ROOT={shlex.quote(cache_root)}\n"
        f"SRC={shlex.quote(wsl_src_dir)}\n"
        'mkdir -p "$ROOT"\n'
        'FREE_KB=$(df -Pk "$ROOT" | tail -n 1 | awk "{print \\$4}")\n'
        'NEED_KB=$(du -sk "$SRC" | awk "{print \\$1}")\n'
        'echo "FREE_KB=$FREE_KB"\n'
        'echo "NEED_KB=$NEED_KB"\n'
    )
    res = _run_wsl_script_sync(script, distro=distro, timeout=120.0)
    if res.returncode != 0:
        return None, None
    free_kb = None
    need_kb = None
    for line in (res.stdout or "").splitlines():
        if line.startswith("FREE_KB="):
            free_kb = int(line.split("=", 1)[1].strip())
        elif line.startswith("NEED_KB="):
            need_kb = int(line.split("=", 1)[1].strip())
    if free_kb is None or need_kb is None:
        return None, None
    free_gb = free_kb // (1024 * 1024)
    need_gb = max(1, (need_kb + (1024 * 1024) - 1) // (1024 * 1024))
    return free_gb, need_gb


def _inspect_single_db(
    db_key: str,
    cache_root: str,
    wsl_ready: bool,
    distro: str,
) -> int:
    """只读打印单个数据库的 Windows 源与 WSL ext4 缓存状态。"""
    folder, markers = _DB_SPECS[db_key]
    win_dir = ToolConfig.get_db_dir(folder, required_files=markers)
    missing_win = find_missing_markers(win_dir, markers) if win_dir.exists() else list(markers)
    fp_win = compute_db_marker_fingerprint(win_dir, markers) if not missing_win else ""
    target_wsl = f"{cache_root.rstrip('/')}/{folder}"

    print(f"[{db_key}] Windows 源目录: {win_dir}")
    print(f"  源完整性: {'完整' if not missing_win else f'缺失 {len(missing_win)} 项'} | 指纹: {fp_win or '-'}")

    if not wsl_ready:
        print(f"  WSL ext4 缓存 ({target_wsl}): 未探测（WSL 当前不可用或未就绪）")
        return 0

    wsl_info = _probe_wsl_target_status(distro, target_wsl, markers)
    if wsl_info.get("exists") != "1":
        print(f"  WSL ext4 缓存 ({target_wsl}): 尚未同步（将默认使用 drvfs）")
        return 0

    fp_wsl = wsl_info.get("fp", "")
    matched = bool(fp_win and fp_wsl and fp_win == fp_wsl and wsl_info.get("missing") == "0")
    print(
        f"  WSL ext4 缓存 ({target_wsl}): 存在 (大小={wsl_info.get('size', '-')}, "
        f"缺失标记={wsl_info.get('missing', '?')}, 指纹={fp_wsl or '-'}, 一致={'是' if matched else '否'})"
    )
    return 0


def _sync_single_db(
    db_key: str,
    cache_root: str,
    min_free_gb: float,
    dry_run: bool,
    distro: str,
) -> int:
    """执行单个数据库到 WSL ext4 缓存的安全同步。"""
    folder, markers = _DB_SPECS[db_key]
    win_dir = ToolConfig.get_db_dir(folder, required_files=markers)
    missing_win = find_missing_markers(win_dir, markers) if win_dir.exists() else list(markers)
    if missing_win:
        print(f"[ERROR] {db_key} Windows 源目录不完整 ({win_dir})，缺少: {', '.join(missing_win[:5])}")
        return 1

    fp_win = compute_db_marker_fingerprint(win_dir, markers)
    wsl_src = WSLManager.to_wsl_path(str(win_dir))
    target_wsl = f"{cache_root.rstrip('/')}/{folder}"

    free_gb, need_gb = _probe_wsl_disk_and_src_gb(distro, wsl_src, cache_root)
    if free_gb is None or need_gb is None:
        print(f"[ERROR] 无法获取 WSL 磁盘容量或源目录大小 ({wsl_src})")
        return 1

    remaining_after = free_gb - need_gb
    print(
        f"[{db_key}] 源={wsl_src} -> 目标={target_wsl} | "
        f"估算体积={need_gb}GB | WSL 剩余={free_gb}GB | 同步后余量={remaining_after}GB"
    )
    if remaining_after < min_free_gb:
        print(
            f"[ERROR] 拒绝同步 {db_key}：同步后剩余空间 ({remaining_after}GB) "
            f"低于保护阈值 ({min_free_gb}GB)，为保护宿主机磁盘空间已中止。"
        )
        return 1

    if dry_run:
        print(f"[DRY-RUN] 检查通过，将同步指纹 {fp_win} 至 {target_wsl}（未实际拷贝文件）")
        return 0

    meta_payload = json.dumps(
        {
            "db_key": db_key,
            "folder": folder,
            "fingerprint": fp_win,
            "marker_count": len(markers),
            "synced_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        ensure_ascii=False,
        indent=2,
    )
    meta_b64 = base64.b64encode(meta_payload.encode("utf-8")).decode("ascii")

    sync_script = (
        "set -e\n"
        f"SRC={shlex.quote(wsl_src)}\n"
        f"DST={shlex.quote(target_wsl)}\n"
        f"FP={shlex.quote(fp_win)}\n"
        f"FP_FILE={shlex.quote(SYNC_FINGERPRINT_FILENAME)}\n"
        'mkdir -p "$DST"\n'
        "if command -v rsync >/dev/null 2>&1; then\n"
        '  rsync -a --delete --info=progress2 "$SRC/" "$DST/"\n'
        "else\n"
        '  cp -au "$SRC/." "$DST/"\n'
        "fi\n"
        'printf "%s\\n" "$FP" > "$DST/$FP_FILE"\n'
        f"echo {shlex.quote(meta_b64)} | base64 -d > \"$DST/sync_meta.json\"\n"
    )
    encoded_sync = base64.b64encode(sync_script.encode("utf-8")).decode("ascii")
    res = subprocess.run(
        ["wsl", "-d", distro, "-u", "root", "bash", "-lc", f"echo {encoded_sync} | base64 -d | bash"],
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=3600,
    )
    if res.returncode != 0:
        print(f"[ERROR] {db_key} 同步失败（退出码 {res.returncode}）")
        return 1

    print(f"[OK] {db_key} 已同步至 {target_wsl}（fingerprint={fp_win}）")
    return 0


def _clean_single_db(db_key: str, cache_root: str, distro: str) -> int:
    """安全清理指定数据库的 WSL ext4 缓存目录。"""
    folder, _ = _DB_SPECS[db_key]
    target_wsl = f"{cache_root.rstrip('/')}/{folder}"
    if ".." in target_wsl or not target_wsl.startswith("/"):
        print(f"[ERROR] 非法缓存路径: {target_wsl}")
        return 1
    res = _run_wsl_script_sync(f"rm -rf -- {shlex.quote(target_wsl)}\n", distro=distro, timeout=120.0)
    if res.returncode != 0:
        print(f"[ERROR] 清理 {target_wsl} 失败: {(res.stderr or res.stdout or '').strip()}")
        return 1
    print(f"[OK] 已清理 WSL ext4 缓存: {target_wsl}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="可选同步 Pharokka/Phold 数据库到 WSL ext4 缓存")
    parser.add_argument("--db", choices=["pharokka", "phold", "all"], default="all", help="目标数据库")
    parser.add_argument("--cache-root", default=get_wsl_db_cache_root(), help="WSL ext4 缓存根目录")
    parser.add_argument("--min-free-gb", type=float, default=20.0, help="同步后保留的最小剩余空间(GB)")
    parser.add_argument("--status", action="store_true", help="只读检查源目录与 WSL 缓存状态")
    parser.add_argument("--dry-run", action="store_true", help="演练同步前校验而不拷贝数据")
    parser.add_argument("--clean", action="store_true", help="清理指定 WSL ext4 缓存目录")
    args = parser.parse_args(argv)

    targets = ["pharokka", "phold"] if args.db == "all" else [args.db]
    wsl_ok, distro_or_reason = WSLManager.check_wsl_exec_sync(timeout=8.0)

    if args.status:
        distro = distro_or_reason if wsl_ok else ""
        if not wsl_ok:
            print(f"[WARN] WSL 状态: {distro_or_reason}")
        else:
            print(f"[INFO] WSL 发行版: {distro} | 缓存根目录: {args.cache_root}")
        rc = 0
        for key in targets:
            rc |= _inspect_single_db(key, args.cache_root, wsl_ok, distro)
        return rc

    if not wsl_ok:
        print(f"[ERROR] WSL 不可用，无法执行操作: {distro_or_reason}")
        return 1

    distro = distro_or_reason
    if args.clean:
        rc = 0
        for key in targets:
            rc |= _clean_single_db(key, args.cache_root, distro)
        return rc

    rc = 0
    for key in targets:
        rc |= _sync_single_db(key, args.cache_root, args.min_free_gb, args.dry_run, distro)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
