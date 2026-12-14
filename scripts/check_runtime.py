# -*- coding: utf-8 -*-
"""运行环境自检：确认「代码/数据是否真的生效」。

用法（在仓库根目录）：
    .\\.venv\\Scripts\\python.exe scripts\\check_runtime.py

输出：仓库与构建信息、正在运行的客户端/服务进程、所有候选 strain.db 的读数计数。
把输出发回即可定位「改了代码但界面不变 / 读数重启丢失」。
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except Exception as exc:  # pragma: no cover - 诊断脚本容错
        return f"<failed: {exc}>"


def build_info() -> None:
    print("== 仓库 ==")
    print(f"repo: {REPO}")
    print(f"version.json: {(REPO / 'version.json').read_text(encoding='utf-8') if (REPO / 'version.json').exists() else 'missing'}")
    print(f"git: {_run(['git', 'rev-parse', '--short', 'HEAD'])} {_run(['git', 'status', '--short'])[:200]}")
    index = REPO / "src" / "web-next" / "dist" / "index.html"
    print("\n== 前端构建 ==")
    if not index.exists():
        print("dist/index.html: missing")
        return
    html = index.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"assets/index-[A-Za-z0-9_-]+\.js", html)
    print(f"dist/index.html mtime: {index.stat().st_mtime_ns}")
    print(f"dist entry: {match.group(0) if match else 'unknown'}")
    packaged = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "NCBI Bio-Station" / "resources" / "web-next-dist" / "index.html"
    print(f"packaged resources index: {packaged} exists={packaged.exists()}")


def running_processes() -> None:
    print("\n== 进程 / 端口 ==")
    out = _run(["tasklist", "/FO", "CSV", "/NH"])
    hits = [line for line in out.splitlines() if re.search(r"electron|Bio-Station|python", line, re.I)]
    for line in hits[:12]:
        print(line)
    net = _run(["netstat", "-ano"])
    for line in net.splitlines():
        if ":8765" in line and "LISTENING" in line:
            print(line)


def db_stats(label: str, path: Path) -> None:
    if not path.exists():
        print(f"{label}: {path} (不存在)")
        return
    try:
        conn = sqlite3.connect(f"file:{quote(path.resolve().as_posix(), safe='/:')}?mode=ro", uri=True)
        try:
            panels = conn.execute("SELECT COUNT(*) FROM matching_panels").fetchone()[0]
            plates = conn.execute("SELECT COUNT(*) FROM matching_plates").fetchone()[0]
            read_plates = conn.execute("SELECT COUNT(*) FROM matching_plates WHERE status='read'").fetchone()[0]
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN plate_id IS NOT NULL THEN 1 ELSE 0 END),0), MAX(updated_at) FROM phage_host_assays"
            ).fetchone()
        finally:
            conn.close()
        print(
            f"{label}: {path}\n  panels={panels} plates={plates} read_plates={read_plates} "
            f"assays={row[0]} with_plate={row[1]} last_assay={row[2]}"
        )
    except Exception as exc:
        print(f"{label}: {path} 读取失败 {exc}")


def databases() -> None:
    print("\n== 数据库候选 ==")
    db_stats("仓库库", REPO / "database" / "strain.db")
    for env_name in ("BIOSTATION_DATA_DIR", "NCBI_DATA_DIR"):
        env_dir = (os.environ.get(env_name) or "").strip()
        if env_dir:
            db_stats(f"{env_name} 库", Path(env_dir) / "database" / "strain.db")
    appdata = os.environ.get("APPDATA")
    if appdata:
        db_stats("用户数据目录库", Path(appdata) / "NCBI Bio-Station" / "data" / "database" / "strain.db")


def main() -> int:
    build_info()
    running_processes()
    databases()
    print("\n提示：界面里 设置 → 系统参数 顶部也会显示「当前页面加载」的前端入口，可与上面的 dist entry 对照。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
