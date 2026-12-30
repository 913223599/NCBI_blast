# -*- coding: utf-8 -*-
"""
WSL 端运行的 Phold 常驻 ProstT5 GPU 推理 Worker 入口脚本 (phold_resident_worker.py)

由宿主机 PholdGpuWorkerClient 通过 `wsl -d <distro> -u root python3 -u <script> <model_dir> <threads> <idle_sec>` 启动，
在进程生命周期内常驻 ProstT5_fp16 编码器与 3Di CNN 预测头在显存中，按 stdin/stdout JSONL 协议接单预测。
"""
from __future__ import annotations

import gc
import importlib
import json
import os
import select
import sys
import time
from pathlib import Path
from typing import Any

MARKER = "__PHOLD_WORKER_JSON__:"


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(MARKER + json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

    model_dir = Path(sys.argv[1])
    threads = max(1, int(sys.argv[2]))
    idle_timeout = max(15.0, float(sys.argv[3]))

    # 本脚本仅由 WSL 内 phold 专属 Python 解释器执行，经 importlib 加载 WSL 端 phold 模块
    torch: Any = importlib.import_module("torch")
    predict_3Di: Any = importlib.import_module("phold.features.predict_3Di")
    handle_genbank: Any = importlib.import_module("phold.io.handle_genbank")
    predict_cmd: Any = importlib.import_module("phold.subcommands.predict")
    constants_mod: Any = importlib.import_module("phold.utils.constants")

    get_genbank = handle_genbank.get_genbank
    subcommand_predict = predict_cmd.subcommand_predict
    CNN_DIR = constants_mod.CNN_DIR

    model_name = "Rostlab/ProstT5_fp16"
    checkpoint_path = Path(CNN_DIR) / "cnn_chkpnt" / "model.pt"
    use_cpu = not torch.cuda.is_available()

    t_load = time.perf_counter()
    orig_get_t5 = predict_3Di.get_T5_model
    orig_load_pred = predict_3Di.load_predictor

    cached_model, cached_vocab = orig_get_t5(model_dir, model_name, use_cpu, threads)
    cached_pred = orig_load_pred(checkpoint_path)
    if not use_cpu:
        cached_model = cached_model.half()
        cached_pred = cached_pred.half()
    cached_model = cached_model.eval()
    cached_pred = cached_pred.eval()
    cache: dict[str, Any] = {"model": cached_model, "vocab": cached_vocab, "pred": cached_pred}

    def _cached_get_t5(_dir: Any, _name: Any, _cpu: Any, _threads: Any) -> tuple[Any, Any]:
        return cache["model"], cache["vocab"]

    def _cached_load_pred(_ckpt: Any) -> Any:
        return cache["pred"]

    predict_3Di.get_T5_model = _cached_get_t5
    predict_3Di.load_predictor = _cached_load_pred

    _emit(
        {
            "event": "ready",
            "device": "cpu" if use_cpu else torch.cuda.get_device_name(0),
            "use_cpu": use_cpu,
            "load_sec": round(time.perf_counter() - t_load, 2),
            "pid": os.getpid(),
        }
    )

    while True:
        ready, _, _ = select.select([sys.stdin], [], [], idle_timeout)
        if not ready:
            sys.stderr.write(
                f"[phold_worker] idle timeout reached ({idle_timeout:g}s without ping/predict), "
                "releasing GPU memory and exiting\n"
            )
            sys.stderr.flush()
            break
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except Exception as exc:
            _emit({"ok": False, "error": f"invalid json: {exc}"})
            continue

        cmd = req.get("cmd")
        if cmd == "shutdown":
            _emit({"ok": True, "event": "bye"})
            break
        if cmd == "ping":
            _emit({"ok": True, "event": "pong"})
            continue
        if cmd != "predict":
            _emit({"ok": False, "error": f"unknown cmd: {cmd}"})
            continue

        t0 = time.perf_counter()
        try:
            in_gbk = str(req["input_gbk"])
            out_dir = Path(req["out_dir"])
            out_dir.mkdir(parents=True, exist_ok=True)
            prefix = str(req.get("prefix") or "phold")
            batch_size = max(1, int(req.get("batch_size") or 8))
            mask_thr = float(req.get("mask_threshold", 25.0))
            req_threads = max(1, int(req.get("threads") or threads))

            gb_dict, method = get_genbank(in_gbk)
            if not gb_dict or not method:
                raise RuntimeError(f"无法解析清洗后的 GenBank 文件: {in_gbk}")

            ok = subcommand_predict(
                gb_dict=gb_dict,
                method=method,
                output=out_dir,
                prefix=prefix,
                cpu=use_cpu,
                omit_probs=False,
                model_dir=model_dir,
                model_name=model_name,
                checkpoint_path=checkpoint_path,
                batch_size=batch_size,
                proteins_flag=False,
                fasta_flag=False,
                save_per_residue_embeddings=False,
                save_per_protein_embeddings=False,
                threads=req_threads,
                mask_threshold=mask_thr,
                hyps=False,
            )
            elapsed = round(time.perf_counter() - t0, 2)
            _emit({"ok": bool(ok), "elapsed_sec": elapsed})
        except Exception as exc:
            _emit({"ok": False, "error": str(exc)})
        finally:
            gc.collect()
            if torch.cuda.is_available():
                try:
                    torch.cuda.empty_cache()
                except Exception as exc:
                    sys.stderr.write(f"[phold_worker] empty_cache warn: {exc}\n")

    cache.clear()
    gc.collect()
    if torch.cuda.is_available():
        try:
            torch.cuda.empty_cache()
        except Exception as exc:
            sys.stderr.write(f"[phold_worker] final empty_cache warn: {exc}\n")


if __name__ == "__main__":
    main()
