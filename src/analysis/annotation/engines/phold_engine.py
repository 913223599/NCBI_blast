# -*- coding: utf-8 -*-
"""
Phold AI 蛋白质三维结构感知与折叠增强引擎 (PholdEngine)
结合 ESMFold 深度学习空间折叠与 Foldseek 结构域比对，专司破解未知与假定蛋白 (hypothetical protein)
"""
import asyncio
import json
import logging
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from Bio import SeqIO

from .base import BaseAnnotationEngine
from .phold_sanitizer import prepare_phold_input_gbk
from .phold_worker_client import (
    abort_phold_gpu_worker,
    predict_with_resident_worker,
    release_phold_gpu_worker,
)
from ..fuser import AnnotationFuser
from ..types import AnnotationRunRequest, FeatureItem
from ....core.bio_db_markers import PHOLD_DB_MARKERS
from ....core.bio_runtime.phold_adapter import check_phold_db_ready, release_gpu_memory
from ....core.bio_runtime.process_control import TaskCancelledError

logger = logging.getLogger("analysis.annotation.engines.phold")

_PROBE_CACHE_TTL_SEC = 300.0
_availability_cache: Dict[str, Any] = {"ts": 0.0, "ok": False, "reason": None, "db_key": ""}
_gpu_probe_cache: Dict[str, Any] = {"ts": 0.0, "probe": None}


class PholdEngine(BaseAnnotationEngine):
    """Phold 3D 结构深度增强引擎"""

    def __init__(self):
        super().__init__(name="Phold AI")
        self.unavailable_reason: Optional[str] = None

    @staticmethod
    def _parse_gpu_probe_output(stdout: str) -> Dict[str, Any]:
        """解析 WSL Phold GPU 运行态探测输出的 JSON 载荷。"""
        text = (stdout or "").strip()
        if not text:
            return {"ok": False, "error": "empty probe output"}
        for line in reversed(text.splitlines()):
            candidate = line.strip()
            if not candidate.startswith("{"):
                continue
            try:
                data = json.loads(candidate)
                if isinstance(data, dict):
                    data.setdefault("ok", True)
                    return data
            except Exception as _exc:
                logger.debug("phold_engine JSON 行解析跳过: %s", _exc)
                continue
        return {"ok": False, "error": text[:200]}

    @staticmethod
    def _format_gpu_probe_notice(probe: Dict[str, Any]) -> Tuple[str, str]:
        """将 WSL Phold GPU 运行态探测结果格式化为 (日志级别, 提示信息)。"""
        if not probe.get("ok"):
            err = probe.get("error") or "unknown error"
            return ("info", f"Phold AI GPU 运行态预检未完成，将按默认环境继续执行 ({err})")

        has_gpu = bool(probe.get("has_wsl_gpu"))
        kernel_ok = bool(probe.get("kernel_ok"))
        torch_ver = str(probe.get("torch_version") or "unknown")
        device_name = str(probe.get("device_name") or "CUDA GPU")
        py_bin = str(probe.get("python_bin") or "python3")

        if kernel_ok:
            return (
                "info",
                f"Phold AI 已启用 GPU 加速: {device_name} (torch {torch_ver}, python={py_bin})",
            )

        if has_gpu:
            detail = str(probe.get("error") or "CUDA 不可用或计算内核不兼容")
            return (
                "warning",
                "检测到 WSL GPU 设备 (/dev/dxg)，但 Phold 当前解释器无法执行 CUDA kernel "
                f"({py_bin}, torch={torch_ver}, reason={detail})。"
                "可能安装了 CPU 版 PyTorch、CUDA 架构不匹配 (如 RTX 50 系列需 cu128) 或存在 ~/.local 阴影包，"
                "请运行 scripts/fix_phold_gpu_wsl.ps1 或 scripts/setup_phold.sh 修复。",
            )

        return ("info", "当前 WSL 未检测到 GPU 透传，Phold AI 将使用 CPU 模式运行")

    async def _probe_wsl_gpu_runtime(self) -> Dict[str, Any]:
        """探测 WSL root 上下文中 phold 实际解释器的 GPU 与 CUDA kernel 可用性（带会话级 TTL 缓存）。"""
        now = time.monotonic()
        cached_probe = _gpu_probe_cache.get("probe")
        if (
            isinstance(cached_probe, dict)
            and cached_probe.get("ok")
            and (now - float(_gpu_probe_cache.get("ts") or 0.0)) < _PROBE_CACHE_TTL_SEC
        ):
            return dict(cached_probe)

        from ....assembly.env.wsl_manager import WSLManager

        ready, wsl_reason = await WSLManager.ensure_ready(retries=1, timeout=8.0)
        if not ready:
            return {"ok": False, "error": wsl_reason}

        distro = WSLManager.get_best_distro()
        py_one_liner = (
            "import json,os; "
            "r={'has_wsl_gpu':os.path.exists('/dev/dxg'),'python_bin':'','torch_version':'','torch_file':'','cuda_version':'','cuda_available':False,'kernel_ok':False,'device_name':'','error':''}; "
            "import sys; r['python_bin']=sys.executable; "
            "\ntry:\n"
            " import torch\n"
            " r['torch_version']=getattr(torch,'__version__','')\n"
            " r['torch_file']=getattr(torch,'__file__','')\n"
            " r['cuda_version']=str(getattr(getattr(torch,'version',None),'cuda','') or '')\n"
            " r['cuda_available']=bool(torch.cuda.is_available())\n"
            " if r['cuda_available']:\n"
            "  r['device_name']=torch.cuda.get_device_name(0)\n"
            "  _=(torch.zeros(1).cuda()+1).item()\n"
            "  r['kernel_ok']=True\n"
            "  torch.cuda.empty_cache()\n"
            "except Exception as e:\n"
            " r['error']=str(e)\n"
            "print(json.dumps(r,ensure_ascii=False))"
        )
        # 用单行 base64/heredoc 无引号风险方式执行，避免不同 shell 引号嵌套失效
        import base64

        encoded_py = base64.b64encode(py_one_liner.encode("utf-8")).decode("ascii")
        bash_script = (
            "PHOLD_BIN=$(command -v phold 2>/dev/null || true); "
            "PY_BIN=''; "
            "if [ -n \"$PHOLD_BIN\" ] && [ -r \"$PHOLD_BIN\" ]; then "
            "  SHEBANG=$(head -n 1 \"$PHOLD_BIN\" | sed -n 's/^#![[:space:]]*//p'); "
            "  case \"$SHEBANG\" in */env\\ *) PY_BIN=$(echo \"$SHEBANG\" | awk '{print $2}') ;; *) PY_BIN=$(echo \"$SHEBANG\" | awk '{print $1}') ;; esac; "
            "fi; "
            "[ -x \"$PY_BIN\" ] || PY_BIN=$(command -v python3 || true); "
            "if [ -z \"$PY_BIN\" ]; then echo '{\"ok\":false,\"error\":\"python3 not found\"}'; exit 0; fi; "
            f"OUT=$(echo '{encoded_py}' | base64 -d | \"$PY_BIN\" - 2>/dev/null || true); "
            "if [ -z \"$OUT\" ]; then echo '{\"ok\":false,\"error\":\"probe failed\"}'; else echo \"$OUT\"; fi"
        )
        # 整个脚本经 base64 传输：Windows -> WSL 的 argv 传递会吃掉/展开 $VAR 与引号，
        # 直接传原始脚本会让 head -n 1 "$PHOLD_BIN" 变成 head -n 1 ""
        encoded_script = base64.b64encode(bash_script.encode("utf-8")).decode("ascii")
        self._raise_if_cancelled("Phold GPU 探测前任务已取消")
        try:
            res = await asyncio.to_thread(
                subprocess.run,
                [
                    "wsl",
                    "-d",
                    distro,
                    "-u",
                    "root",
                    "bash",
                    "-lc",
                    f"echo {encoded_script} | base64 -d | bash",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            probe = self._parse_gpu_probe_output(res.stdout)
            if not probe.get("ok") and res.stderr:
                probe["error"] = (res.stderr.strip() or probe.get("error") or "")[:200]
            if probe.get("ok"):
                _gpu_probe_cache["ts"] = time.monotonic()
                _gpu_probe_cache["probe"] = dict(probe)
            return probe
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def is_available(self) -> bool:
        from ....assembly.engine.runner import CommandRunner
        from ....assembly.env.wsl_manager import WSLManager
        from ....workbench.models.tool_config import ToolConfig

        db_dir = ToolConfig.get_db_dir("phold_db", required_files=PHOLD_DB_MARKERS)
        now = time.monotonic()
        db_key = str(db_dir)
        if (
            _availability_cache.get("ok")
            and _availability_cache.get("db_key") == db_key
            and (now - float(_availability_cache.get("ts") or 0.0)) < _PROBE_CACHE_TTL_SEC
            and db_dir.exists()
        ):
            self.unavailable_reason = None
            return True

        if not (db_dir.exists() and any(db_dir.iterdir())):
            self.unavailable_reason = f"Phold 数据库未就绪: {db_dir}"
            logger.warning(self.unavailable_reason)
            return False

        db_ready, missing = check_phold_db_ready(db_dir)
        if not db_ready:
            self.unavailable_reason = (
                f"Phold 数据库不完整（{db_dir} 缺少 {', '.join(missing[:4])} 等 {len(missing)} 项）"
            )
            logger.warning(self.unavailable_reason)
            return False

        ready, wsl_reason = await WSLManager.ensure_ready(retries=2, timeout=8.0)
        if not ready:
            self.unavailable_reason = f"{wsl_reason}，无法调用 phold（数据库文件已存在）"
            logger.warning(self.unavailable_reason)
            return False

        runner = CommandRunner(step_name="PholdCheck", logger=logger, is_wsl=True)
        available = (await runner.run_command(["which", "phold"], silence_errors=True, timeout=15.0)) == 0
        if not available:
            self.unavailable_reason = "WSL 中未安装 phold，请先运行 scripts/setup_phold.sh"
            logger.warning(self.unavailable_reason)
        else:
            _availability_cache.update({"ts": time.monotonic(), "ok": True, "reason": None, "db_key": db_key})
        return available

    @staticmethod
    def _make_phold_output_handler(
        on_progress: Optional[Callable[[int, str, Optional[str]], None]],
        recent_error_lines: List[str],
    ) -> Callable[[str], None]:
        state = {"pct": 5}

        def _handle(line: str) -> None:
            if not line:
                return
            clean_l = line.strip()
            lower_l = clean_l.lower()
            if "error" in lower_l or "exception" in lower_l or "traceback" in lower_l:
                recent_error_lines.append(clean_l)
                if len(recent_error_lines) > 6:
                    del recent_error_lines[:-6]
            if not on_progress:
                return
            if "using device:" in lower_l:
                if "cuda" in lower_l:
                    logger.info("Phold 运行设备确认: %s", clean_l)
                else:
                    logger.warning("Phold 运行设备回退: %s", clean_l)
                state["pct"] = max(state["pct"], 60)
                on_progress(state["pct"], f"Phold AI 计算设备: {clean_l}", clean_l)
            elif "no available gpu was found" in lower_l or "prostt5 will be run with cpu only" in lower_l:
                logger.warning("Phold AI 回退至纯 CPU 执行: %s", clean_l)
                state["pct"] = max(state["pct"], 60)
                on_progress(state["pct"], f"Phold AI 未检测到可用 CUDA，正使用 CPU 执行: {clean_l}", clean_l)
            elif "cuda out of memory" in lower_l or "outofmemoryerror" in lower_l:
                logger.error("Phold AI GPU 显存溢出: %s", clean_l)
                on_progress(state["pct"], f"Phold AI GPU 显存不足: {clean_l}", clean_l)
            elif "createdb" in clean_l or "Foldseek createdb" in clean_l:
                state["pct"] = max(state["pct"], 65)
                on_progress(state["pct"], "Phold AI [2/4]: 正在构建蛋白质空间特征数据库 (Foldseek)...", clean_l)
            elif "easy-search" in clean_l or "structure match" in clean_l or "searching" in lower_l:
                state["pct"] = max(state["pct"], 80)
                on_progress(state["pct"], "Phold AI [3/4]: 正在执行 Foldseek 三维构象空间比对...", clean_l)
            elif "predict" in clean_l or "ESM" in clean_l or "prostt5" in lower_l or "embedding" in lower_l:
                state["pct"] = max(state["pct"], 40)
                on_progress(state["pct"], "Phold AI [1/4]: 正在执行 ProstT5 3D 结构折叠预测...", clean_l)
            elif "topfunction" in lower_l or "merge" in lower_l or "filter" in lower_l:
                state["pct"] = max(state["pct"], 95)
                on_progress(state["pct"], "Phold AI [4/4]: 正在筛选最优结构预测并生成增强模型...", clean_l)
            else:
                on_progress(state["pct"], f"Phold AI 正在运行: {clean_l[:55]}...", clean_l)

        return _handle

    @staticmethod
    def _parse_phold_gbk_candidates(
        phold_gbk: Path,
        safe_to_orig: Dict[str, str],
    ) -> List[FeatureItem]:
        candidates: List[FeatureItem] = []
        with open(phold_gbk, "r", encoding="utf-8", errors="ignore") as f:
            for rec in SeqIO.parse(f, "genbank"):
                orig_cid = safe_to_orig.get(str(rec.id or "").strip(), str(rec.id or "").strip())
                for feat in rec.features:
                    if feat.type in ("source", "gene"):
                        continue
                    q = feat.qualifiers
                    lt = q.get("locus_tag", [""])[0]
                    prod = q.get("product", ["hypothetical protein"])[0]
                    trans = q.get("translation", [""])[0]
                    gene_name = q.get("gene", [None])[0]
                    phold_func = q.get("function", q.get("phold_annotation", q.get("note", [None])))[0]

                    f_start = int(feat.location.start) + 1
                    f_end = int(feat.location.end)
                    f_strand = "+" if (feat.location.strand or 1) >= 0 else "-"

                    candidates.append(
                        FeatureItem(
                            id=lt,
                            locus_tag=lt,
                            contig_id=orig_cid,
                            feature_type=feat.type,
                            start=f_start,
                            end=f_end,
                            strand=f_strand,
                            length_bp=f_end - f_start + 1,
                            gene_name=gene_name,
                            product=prod,
                            translation=trans if trans else None,
                            notes=f"Phold Structure: {phold_func}" if phold_func else None,
                        )
                    )
        return candidates

    def _cleanup_gpu_memory(self):
        """显存红线保护与垃圾回收"""
        release_gpu_memory()

    async def run(
        self,
        input_fasta: Path,
        work_dir: Path,
        req: AnnotationRunRequest,
        threads: int,
        prefix: str,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> Tuple[List[FeatureItem], Dict[str, str]]:
        """基础运行接口"""
        return [], {}

    async def complement_from_gbk(
        self,
        features: List[FeatureItem],
        input_gbk: Path,
        work_dir: Path,
        threads: int,
        on_progress: Optional[Callable[[int, str, Optional[str]], None]] = None
    ) -> int:
        """
        以中间 GenBank 为输入调度 Phold 进行 3D 结构折叠与 Foldseek 补漏
        返回成功识别补全的未知蛋白数量
        """
        self._raise_if_cancelled("Phold 3D 增强启动前任务已取消")
        if not input_gbk.exists() or input_gbk.stat().st_size == 0:
            return 0

        unannotated_count = sum(1 for f in features if f.feature_type == "CDS" and AnnotationFuser.is_unannotated(f.product))
        if unannotated_count == 0:
            logger.info("所有蛋白均已有确切功能，跳过 Phold 3D 补漏")
            return 0

        from ....assembly.engine.runner import CommandRunner
        from ....assembly.env.wsl_manager import WSLManager
        from ....workbench.models.tool_config import ToolConfig

        runner = CommandRunner(step_name="Phold", logger=logger, is_wsl=True, cancel_event=self.cancel_event)
        out_dir = work_dir / "phold_out"
        out_dir.mkdir(parents=True, exist_ok=True)

        # 生成 Phold 专用清洗版临时 GBK：清除冒号/管道符/16字符截断冲突，仅保留未注释假定蛋白，
        # 避免因前噬菌体 header（如 Phage_001|contig_4:1-61575）触发 Phold 1.2.4 ERROR 直接退出。
        sanitized_gbk = out_dir / "phold_sanitized_input.gbk"
        kept_cds, safe_to_orig = prepare_phold_input_gbk(
            input_gbk,
            features,
            sanitized_gbk,
            only_unannotated=True,
        )
        if kept_cds <= 0 or not sanitized_gbk.is_file():
            logger.info("清洗过滤后无符合条件的未注释假定蛋白，跳过 Phold 3D 补漏")
            return 0

        if on_progress:
            on_progress(
                70,
                f"正在调度 Phold AI 蛋白质三维结构感知增强 (仅处理 {kept_cds} 个未注释假定蛋白)...",
                None,
            )

        # 显存红线保护：切换至 WSL Phold GPU 引擎前先清理本进程 GPU 缓存
        self._cleanup_gpu_memory()

        # 预检 WSL 内 phold 实际解释器的 GPU / CUDA kernel 可用性（会话级缓存）
        probe = await self._probe_wsl_gpu_runtime()
        probe_level, probe_msg = self._format_gpu_probe_notice(probe)
        if probe_level == "warning":
            logger.warning(probe_msg)
        else:
            logger.info(probe_msg)
        if on_progress:
            on_progress(72, probe_msg, probe_msg)

        # 建立项目根目录的无空格软链接（不再硬编码特定盘符，兼容项目迁移）
        await asyncio.to_thread(WSLManager.ensure_project_link)
        wsl_threads = await WSLManager.compute_wsl_thread_budget(threads, reserve_vcpus=1)
        distro = WSLManager.get_best_distro()

        # 优先使用已校验指纹的 WSL ext4 数据库缓存，未配置或不一致时自动回退 drvfs
        db_dir = ToolConfig.get_db_dir("phold_db", required_files=PHOLD_DB_MARKERS)
        wsl_db, db_mode = await WSLManager.resolve_wsl_db_dir(
            "phold_db", db_dir, required_files=PHOLD_DB_MARKERS
        )
        wsl_gbk = WSLManager.to_wsl_path(str(sanitized_gbk))

        scratch_root = WSLManager.build_wsl_scratch_dir("phold", input_gbk.stem)
        scratch_in = f"{scratch_root}/input.gbk"
        scratch_pred = f"{scratch_root}/pred"
        scratch_out = f"{scratch_root}/out"

        prep_res = await WSLManager.run_wsl_bash_b64(
            f"set -e\nmkdir -p {shlex.quote(scratch_root)} {shlex.quote(scratch_pred)}\n"
            f"cp -f {shlex.quote(wsl_gbk)} {shlex.quote(scratch_in)}\n",
            timeout=60.0,
        )
        if prep_res.returncode != 0:
            await WSLManager.cleanup_wsl_scratch_dir(scratch_root)
            err = (prep_res.stderr or prep_res.stdout or "").strip()
            raise RuntimeError(f"初始化 Phold WSL 沙盒工作区失败: {err}")

        logger.info(
            "Phold 调度参数: db=%s (mode=%s), threads=%d, kept_unannotated_cds=%d, scratch=%s",
            wsl_db,
            db_mode,
            wsl_threads,
            kept_cds,
            scratch_out,
        )

        phold_batch_size = 8 if bool(probe.get("kernel_ok")) else 1
        recent_error_lines: List[str] = []
        on_phold_output = self._make_phold_output_handler(on_progress, recent_error_lines)

        ret = 1
        unregister_runner = self._register_runner(runner)
        try:
            self._raise_if_cancelled("Phold 推理前任务已取消")
            # 优先使用常驻 WSL ProstT5 GPU Worker（排队期间免重复加载 2.4GB 模型权重），
            # 预测产出 3Di 后交由官方 `phold compare` 执行 Foldseek 比对；异常时无缝回退 `phold run`。
            # 取消期间注册无死锁强杀回调，并严禁因取消回退执行单次 `phold run`。
            unregister_worker_abort = (
                self._cancel_token.register(lambda: abort_phold_gpu_worker("task_cancelled"))
                if self._cancel_token is not None
                else (lambda: None)
            )
            try:
                predict_kwargs: Dict[str, Any] = {
                    "distro": distro,
                    "wsl_db": wsl_db,
                    "wsl_input_gbk": scratch_in,
                    "wsl_pred_dir": scratch_pred,
                    "threads": wsl_threads,
                    "batch_size": phold_batch_size,
                    "mask_threshold": 25.0,
                    "on_log": on_phold_output,
                }
                if self.cancel_event is not None:
                    predict_kwargs["cancel_event"] = self.cancel_event
                pred_ok, pred_msg, reused_warm = await asyncio.to_thread(
                    predict_with_resident_worker,
                    **predict_kwargs,
                )
            finally:
                unregister_worker_abort()

            self._raise_if_cancelled("Phold 3Di 预测期间任务已取消")
            if pred_ok:
                logger.info("Phold 常驻 Worker 3Di 预测完成 (reused_warm=%s): %s", reused_warm, pred_msg)
                if on_progress:
                    on_progress(55, pred_msg, pred_msg)
                compare_cmd = [
                    "bash", "-c",
                    (
                        "export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 && "
                        f"phold compare -i {shlex.quote(scratch_in)} "
                        f"--predictions_dir {shlex.quote(scratch_pred)} "
                        f"-o {shlex.quote(scratch_out)} "
                        f"-d {shlex.quote(wsl_db)} -t {wsl_threads} -f"
                    ),
                ]
                ret = await runner.run_command(
                    compare_cmd,
                    cwd=work_dir,
                    on_output=on_phold_output,
                    raise_on_cancel=True,
                )
            else:
                self._raise_if_cancelled("Phold 3Di 预测期间任务已取消")
                logger.warning("Phold 常驻 Worker 未命中或异常，自动回退单次 phold run: %s", pred_msg)
                release_phold_gpu_worker("fallback_to_cli")
                fallback_cmd = [
                    "bash", "-c",
                    (
                        "export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 && "
                        f"phold run -i {shlex.quote(scratch_in)} -o {shlex.quote(scratch_out)} "
                        f"-d {shlex.quote(wsl_db)} -t {wsl_threads} --batch_size {phold_batch_size} -f"
                    ),
                ]
                ret = await runner.run_command(
                    fallback_cmd,
                    cwd=work_dir,
                    on_output=on_phold_output,
                    raise_on_cancel=True,
                )

            self._raise_if_cancelled("Phold 执行期间任务已取消")
            await WSLManager.sync_scratch_outputs_to_windows(
                scratch_out,
                out_dir,
                ("phold.gbk", "*.gbk", "*.gff", "*.tsv", "*.json", "*.log"),
            )
        except TaskCancelledError:
            raise
        finally:
            unregister_runner()
            await WSLManager.cleanup_wsl_scratch_dir(scratch_root)
            self._cleanup_gpu_memory()

        phold_gbk = out_dir / "phold.gbk"
        if ret != 0 or not phold_gbk.exists() or phold_gbk.stat().st_size == 0:
            err_hint = " | ".join(recent_error_lines[-2:]) if recent_error_lines else f"退出码={ret}"
            raise RuntimeError(f"Phold 执行失败且未产出 phold.gbk ({err_hint})")

        # 解析 Phold 增强产物并按 safe_to_orig 还原原始 contig_id
        phold_candidates = self._parse_phold_gbk_candidates(phold_gbk, safe_to_orig)

        # 流式互补
        features, updated_count = AnnotationFuser.merge_by_coordinates(
            base_features=features,
            incoming_features=phold_candidates,
            engine_name="Phold AI",
            overlap_threshold=0.8
        )

        if on_progress:
            on_progress(100, f"Phold AI 结构感知成功额外识别出 {updated_count} 个结构功能蛋白 (剩余 {unannotated_count - updated_count} 个未知)...", None)

        return updated_count
