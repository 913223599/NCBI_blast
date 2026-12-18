# Phold 冒号崩溃修复与注释/前噬菌体队列显存常驻加速留档（v2.7.107）

## 1. 问题背景
1. **Phold 1.2.4 冒号硬退出与静默吞错**：
   - 前噬菌体发现导出的序列头形如 `>Phage_001|contig_4:1-61575`，写入中间 `ANNO.gbk` 的 `DEFINITION` 行后触发 Phold `precheck_for_colons` 报 `ERROR` 并立刻 `sys.exit(1)`；且 `LOCUS` 截断至 16 字符易致多区段重名，部分 CDS 缺 `ID` 亦触发样式识别失败。
   - `phold_engine.py` 在退出码非 0 时仅记录 warning 并返回 `0`，流水线将其误记为 `[INFO] Phold 补全 0 个假定蛋白`，掩盖了崩溃。
2. **多任务排队重复冷加载显存模型**：
   - 每次注释任务起一次性 WSL `phold run` 子进程，退出即销毁显存；从 `drvfs` 冷加载 ProstT5_fp16 耗时约 33–44 秒，占单条任务 70% 以上时间，且未过滤已注释蛋白、`batch_size=1` 并重复探测 WSL/GPU 环境。
   - 前噬菌体批量扫描同样在每个文件结束后立即卸载显存模型，排队时重复冷加载。

---

## 2. 核心实现

### 2.1 Phold 专用 GBK 清洗与错误透出
- 新增 `src/analysis/annotation/engines/phold_sanitizer.py`（`prepare_phold_input_gbk`）：
  - 将每条 Contig 映射为安全 ASCII 编号（`C0001`...），清除 `LOCUS`/`DEFINITION`/`ACCESSION`/`VERSION` 中的冒号 `:`、管道符 `|` 与 16 字符截断冲突；
  - 仅保留尚未注释的假定蛋白 CDS，统一输出规范 NCBI 风格 qualifiers（无 `phrog`、必含短 `protein_id`），回读 `phold.gbk` 时按映射表还原原始 `contig_id`。
- `src/analysis/annotation/engines/phold_engine.py`：退出码非 0 或未生成 `phold.gbk` 时抛出带关键错误尾行的 `RuntimeError`，由流水线如实记为 `[FAIL]`；并与 `pharokka_engine.py` 一并增加 300s 会话级探测 TTL 缓存。

### 2.2 WSL 常驻 ProstT5 GPU Worker 与两段式调度
- 新增 `src/analysis/annotation/engines/phold_resident_worker.py` 与 `phold_worker_client.py`：
  - 由 WSL 直接 `exec python3 -u` 启动独立常驻进程（stdin/stdout JSONL 协议，无中间 shell 管道劫持），仅首次加载 ProstT5_fp16 + CNN 预测头到显存；
  - 接单复用常驻权重执行 `phold.subcommands.predict.subcommand_predict`（GPU `batch_size=8`）生成 3Di 与概率文件，再交由官方 `phold compare --predictions_dir` 完成 Foldseek 比对与 `phold.gbk` 输出；
  - 单任务后在 Worker 内清理中间激活张量并保留权重；异常时无缝回退清洗版 `phold run`。

### 2.3 队列显存保活与跨模块 8GB GPU 互斥租约
- 新增 `src/core/bio_runtime/gpu_lease.py`：注册跨队列 GPU 占用者及其释放回调，跨模块申请 GPU 时自动先释放前任占用者，避免 8GB 显存双模型 OOM。
- `src/analysis/annotation/queue.py`：队列非空期间保持 Phold Worker 常驻；队列清空、暂停或停止时立即关闭 Worker 彻底归还显存。
- `src/analysis/phage_finder/manager.py` 与 `queue.py`：接入 `gpu_lease`，排队非空期间缓存 Unified/DNA 模型权重复用，队列清空或暂停时自动卸载释放显存。

---

## 3. 验证记录
- **真实样本双轮端到端实测**（`ANNO_87215A2E`，52 个假定蛋白，RTX 4070 Laptop 8GB）：
  - 第 1 轮（冷加载）：加载 `33.43s` + 3Di GPU 推理 `1.75s` + `phold compare` `16.5s` = 总耗时 **`59.44s`**，成功补全 **2 个**假定蛋白（修复前第 6s 崩溃、0 补全）。
  - 第 2 轮（复用常驻显存权重）：加载 **`0.00s`** + 3Di GPU 推理 **`1.39s`** + `phold compare` `15.7s` = 总耗时 **`17.86s`**（提速 **3.3x**）。
  - 队列清空释放后：常驻进程正常退出（`worker_alive=False`），显存完全归还。
- **静态检查与单元测试**：
  - `ruff check` 0 错误；`pyright`（`pyrightconfig.ci.json` 与 `pyrightconfig.json`）均 0 错误。
  - `pytest`：`tests/test_phold_sanitizer_and_gpu_lease.py`、`tests/test_phase1_checkv_integrations.py`、`tests/test_core_layer_and_task_db.py`、`tests/test_static_safety_guards.py`、`tests/test_repo_hygiene.py` 全部通过。
