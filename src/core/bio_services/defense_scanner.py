# -*- coding: utf-8 -*-
"""
公共 DefenseFinder & dbAPIS 抗防御/原核免疫 HMM 扫描服务 (src.core.bio_services.defense_scanner)

职责：
1. 探测本地 `database/defense_finder`（DefenseFinder 模型）与 `database/phagescope/defense_systems/dbAPIS.hmm`；
2. 经 WSL `pyhmmer` 并发扫描氨基酸 FASTA；
3. 将命中精准拆分为噬菌体抗防御因子 (`anti_defense_systems`) 与原核宿主防御系统 (`host_defense_hits`)；
4. 在 WSL/pyhmmer/数据库缺失时优雅降级返回空列表与明确诊断说明。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..bio_db_markers import resolve_db_dir
from ..bio_runtime.process_control import TaskCancelledError, run_cancellable_subprocess
from ..resource_guard import get_safe_cpu_budget
from ..wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available

logger = logging.getLogger("core.bio_services.defense_scanner")
_ORIG_SUBPROCESS_RUN = subprocess.run

_ANTI_DEFENSE_NAME_RE = re.compile(
    r"(?:^acr|\bacr[a-z0-9_-]*|anti[-_ ]?(?:crispr|cbass|thoeris|pycsar|rm|gabija|retron|toxin|restriction)|"
    r"acb\d+|tad\d+|ard[ab]|ocr\b|dar[ab]|dam\b)",
    re.I,
)


def resolve_defense_hmm_paths(db_root: Optional[Path] = None) -> Dict[str, Path]:
    """定位本地 DefenseFinder 与 dbAPIS HMM 模型路径。"""
    libs: Dict[str, Path] = {}
    if db_root is not None:
        df_dir = Path(db_root) / "defense_finder"
        ps_dir = Path(db_root) / "phagescope"
    else:
        df_dir = resolve_db_dir("defense_finder")
        ps_dir = resolve_db_dir("phagescope")

    for cand in (
        df_dir / "defense-finder-models" / "profiles",
        df_dir / "profiles",
        df_dir,
    ):
        try:
            if cand.is_dir() and any(cand.rglob("*.hmm*")):
                libs["defense_finder"] = cand.resolve()
                break
        except OSError:
            continue

    dbapis_cand = ps_dir / "defense_systems" / "dbAPIS.hmm"
    if dbapis_cand.is_file():
        libs["dbapis"] = dbapis_cand.resolve()

    return libs


def parse_defense_scan_payload(
    raw_hits: Dict[str, Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    将原始 pyhmmer 命中 {cds_id: {lib_name: (hmm_name, evalue, bitscore)}}
    拆分为 (anti_defense_systems, host_defense_hits)。
    """
    anti_defense: List[Dict[str, Any]] = []
    host_defense: List[Dict[str, Any]] = []

    for cds_id, lib_map in raw_hits.items():
        if not isinstance(lib_map, dict):
            continue
        for lib_name, hit_tuple in lib_map.items():
            if not isinstance(hit_tuple, (list, tuple)) or len(hit_tuple) < 3:
                continue
            hmm_name = str(hit_tuple[0] or "").strip()
            try:
                evalue = float(hit_tuple[1])
                bitscore = float(hit_tuple[2])
            except (TypeError, ValueError):
                continue
            if not hmm_name:
                continue

            is_anti = lib_name == "dbapis" or bool(_ANTI_DEFENSE_NAME_RE.search(hmm_name))
            item = {
                "cds_id": str(cds_id),
                "hmm_name": hmm_name,
                "library": str(lib_name),
                "evalue": f"{evalue:.2e}",
                "bitscore": round(bitscore, 2),
                "category": "anti_defense" if is_anti else "host_defense",
            }
            if is_anti:
                anti_defense.append(item)
            else:
                host_defense.append(item)

    anti_defense.sort(key=lambda x: x["bitscore"], reverse=True)
    host_defense.sort(key=lambda x: x["bitscore"], reverse=True)
    return anti_defense, host_defense


def scan_defense_and_antidefense(
    query_faa: Path,
    work_dir: Path,
    *,
    threads: int = 0,
    evalue_cutoff: float = 1e-5,
    timeout_sec: int = 600,
    db_root: Optional[Path] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """
    扫描蛋白 FASTA 中的抗防御系统 (dbAPIS / Anti-CRISPR) 与细菌免疫系统 (DefenseFinder)。
    """
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("防御与抗防御系统扫描前任务已被取消")

    faa = Path(query_faa)
    if not faa.is_file() or faa.stat().st_size == 0:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "蛋白 FASTA 为空，跳过防御与抗防御扫描",
            "libraries": {},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    libs = resolve_defense_hmm_paths(db_root=db_root)
    if not libs:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "未检测到 DefenseFinder 或 dbAPIS 本地 HMM 库",
            "libraries": {},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    if not wsl_is_available():
        return {
            "available": False,
            "status": "unavailable",
            "reason": "当前系统未检测到可用的 WSL 环境，已跳过 DefenseFinder HMM 扫描",
            "libraries": {k: str(v) for k, v in libs.items()},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    distro = wsl_get_best_distro() or "Ubuntu"
    wsl_specs = {k: to_wsl_path(str(v)) for k, v in libs.items()}
    n_cpus = get_safe_cpu_budget(requested=threads, reserve_cores=2)

    work_dir.mkdir(parents=True, exist_ok=True)
    out_json_win = (work_dir / "defense_scan_raw.json").resolve()
    out_json_wsl = to_wsl_path(str(out_json_win))
    faa_wsl = to_wsl_path(str(faa.resolve()))
    stage = f"/tmp/defense_scan_{os.getpid()}_{int(time.time() * 1000)}"

    py_script = f"""
import glob, json, os
try:
    import pyhmmer
except ImportError:
    print("NO_PYHMMER")
    raise SystemExit(2)

specs = {json.dumps(wsl_specs)}
e_cut = {float(evalue_cutoff)}
n_cpus = {int(n_cpus)}
faa_path = {json.dumps(faa_wsl)}
out_path = {json.dumps(out_json_wsl)}

abc = pyhmmer.easel.Alphabet.amino()
seqs = []
with pyhmmer.easel.SequenceFile(faa_path, digital=True, alphabet=abc) as sf:
    for s in sf:
        seqs.append(s)

hits = {{}}
def iter_hmms(p):
    if os.path.isdir(p):
        for fp in sorted(glob.glob(os.path.join(p, "*.hmm"))):
            with pyhmmer.plan7.HMMFile(fp) as hf:
                for h in hf:
                    yield h
    elif os.path.isfile(p):
        with pyhmmer.plan7.HMMFile(p) as hf:
            for h in hf:
                yield h

if seqs:
    for lib_name, lib_path in specs.items():
        hmms = list(iter_hmms(lib_path))
        if not hmms:
            continue
        for top in pyhmmer.hmmsearch(hmms, seqs, cpus=n_cpus, E=e_cut):
            hname = top.query.name.decode("utf-8", errors="replace") if isinstance(top.query.name, bytes) else str(top.query.name)
            for hit in top:
                if not hit.included or hit.evalue > e_cut:
                    continue
                qid = hit.name.decode("utf-8", errors="replace") if isinstance(hit.name, bytes) else str(hit.name)
                cur = hits.setdefault(qid, {{}}).get(lib_name)
                if cur is None or float(hit.score) > float(cur[2]):
                    hits[qid][lib_name] = [hname, float(hit.evalue), float(hit.score)]

with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(hits, fh, ensure_ascii=False)
"""

    cmd = (
        f"mkdir -p {stage} && cat <<'PYEOF' > {stage}/run.py\n{py_script}\nPYEOF\n"
        f"python3 {stage}/run.py; rc=$?; rm -rf {stage}; exit $rc"
    )
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("防御与抗防御系统扫描已被用户取消")

    win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if cancel_event is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
            res = run_cancellable_subprocess(
                [],
                timeout=float(timeout_sec),
                cancel_event=cancel_event,
                is_wsl=True,
                wsl_distro=distro,
                wsl_bash_script=cmd,
                use_wsl_login_shell=True,
            )
        else:
            res = subprocess.run(
                ["wsl", "-d", distro, "bash", "-lc", cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                creationflags=win_flags,
            )
    except TaskCancelledError:
        raise
    except Exception as exc:
        logger.warning("DefenseFinder WSL 扫描异常: %s", exc)
        return {
            "available": False,
            "status": "failed",
            "reason": f"DefenseFinder 扫描异常: {exc}",
            "libraries": {k: str(v) for k, v in libs.items()},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    if res.returncode == 2 or "NO_PYHMMER" in (res.stdout or ""):
        return {
            "available": False,
            "status": "unavailable",
            "reason": "WSL 中未安装 pyhmmer，已跳过 DefenseFinder HMM 扫描",
            "libraries": {k: str(v) for k, v in libs.items()},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    if res.returncode != 0 or not out_json_win.is_file():
        return {
            "available": False,
            "status": "failed",
            "reason": f"DefenseFinder 扫描退出码 {res.returncode}",
            "libraries": {k: str(v) for k, v in libs.items()},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    try:
        raw_hits = json.loads(out_json_win.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("解析 DefenseFinder 结果 JSON 失败: %s", exc)
        return {
            "available": False,
            "status": "failed",
            "reason": f"解析扫描输出失败: {exc}",
            "libraries": {k: str(v) for k, v in libs.items()},
            "anti_defense_systems": [],
            "host_defense_hits": [],
        }

    anti_def, host_def = parse_defense_scan_payload(raw_hits)
    return {
        "available": True,
        "status": "ok",
        "reason": f"扫描完成：抗防御因子 {len(anti_def)} 个，原核防御信号 {len(host_def)} 个",
        "libraries": {k: str(v) for k, v in libs.items()},
        "anti_defense_systems": anti_def,
        "host_defense_hits": host_def,
    }
