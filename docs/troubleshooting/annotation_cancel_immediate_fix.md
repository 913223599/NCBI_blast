# 基因组注释任务中途取消无法立即终止根因分析与全链路修复记录

## 1. 问题现象

在基因组功能注释页面执行注释任务过程中，用户点击“取消任务”后，前端虽然收到取消响应并将状态显示为已取消，但后台实际存在以下问题：
- 正在执行的外部计算工具（Pharokka、Prokka、Prodigal、BLASTP、RPS-BLAST、Phold/ProstT5 GPU 常驻 Worker、Foldseek、DefenseFinder/pyhmmer、CheckV、Aragorn/tRNAscan-SE）不会立即终止，继续在宿主机或 WSL VM 中占满 CPU/GPU/显存直至当前阶段自然结束；
- 串行队列 `AnnotationQueue`（`max_workers=1`）持续被已取消任务占着槽位，后续排队任务无法启动；
- 部分阶段异常后触发错误降级或回退（如取消 Pharokka 后自动降级启动 Builtin 引擎，取消 Phold 常驻 Worker 后自动回退启动单次 `phold run`）；
- 取消后若磁盘已写出阶段 1 的 `features.json`，重新点开历史任务会被前端误改写为 `completed`。

## 2. 根因清单

1. **流水线仅置布尔标志**：`AnnotationPipeline.cancel()` 仅设置 `self._is_cancelled = True`，只在各大阶段间隙检查，未中止任何正在运行的异步或同步子进程。
2. **WSL 子进程仅杀宿主机桥接进程**：`CommandRunner.terminate()` 仅对 `wsl.exe` 调用 `process.terminate()`，WSL Linux 内部子进程树（`pharokka.py` / `mmseqs` / `pyhmmer` / `foldseek` 等）成为孤儿进程继续运行，且无进程树级 `taskkill /T /F` 与 WSL `setsid` PGID 组查杀。
3. **Phold 常驻 GPU Worker 取消死锁与错误回退**：`PholdGpuWorkerClient.predict()` 持有 `self._lock` 阻塞等待 `_read_json_response()`，调用 `shutdown()` 抢同一把锁会死锁至推理结束；且 `PholdEngine` 未区分取消与失败，取消后反而回退执行 `phold run`。
4. **同步阻塞 `subprocess.run` 无法响应取消**：阶段 2 同源打捞（PhageScope / PhaRBP / Swiss-Prot / CDD/Pfam）、阶段 6 安全审计（PhageScope / CARD / VFDB / DefenseFinder）、阶段 6.5 CheckV 与非编码 RNA 扫描均使用阻塞式 `subprocess.run()`，无法在子进程运行期间响应取消，也未在子库间检查取消状态。
5. **异常吞没与降级误触发**：阶段 1 降级逻辑与 `execute()` 顶层 `except Exception` 未优先传播取消异常，导致取消后触发 Builtin 降级或将任务覆写为 `failed`。
6. **出队竞态、队列关闭传播与 DB 终态缺失**：出队到注册 `_active_pipelines` 间存在取消竞态窗口；`AnnotationDB.mark_completed` / `mark_failed` 未对 `cancelled` 终态加 `AND status != 'cancelled'` 保护；FastAPI `/cancel` 路由同步阻塞事件循环。
7. **前端历史回看覆写与兜底轮询漏态**：`useAnnotation.ts` 的 `loadTaskResult()` 在 `data.features.length > 0` 时将 `cancelled` 强行改写为 `completed`，且 `onPollTick` 未处理 `cancelled` 状态收敛。

## 3. 修复方案与关键改动

1. **统一可取消进程控制原语（`src/core/bio_runtime/process_control.py`）**
   - 新增 `TaskCancelledError`、`CancellationToken`（跨线程安全即时回调注册与触发）、`kill_windows_process_tree`（`taskkill /PID /T /F`）、`kill_wsl_process_group`（`setsid -w` + PGID 组 `TERM -> KILL`）及同步可取消执行器 `run_cancellable_subprocess`。
2. **升级 `CommandRunner`（`src/assembly/engine/runner.py`）**
   - 支持注入 `cancel_event` 与 `raise_on_cancel`；WSL 长任务自动经 `setsid -w bash -s` 记录 PGID；通过 `asyncio.wait` 监听取消事件，在 `terminate()` 或 `cancel_event` 置位时毫秒级同时销毁 WSL 进程组与 Windows 进程树。
3. **Phold 常驻 Worker 无死锁强杀（`src/analysis/annotation/engines/phold_resident_worker.py`、`phold_worker_client.py`、`phold_engine.py`）**
   - Worker `ready` 响应上报 WSL Linux `pid`；客户端增加独立轻锁 `_abort_lock` 与 `abort_active_prediction()`，不争抢 `_lock` 即可立即强杀 WSL GPU 进程并释放显存；启动冷加载与推理读取均响应 `cancel_event`；取消时严禁回退 `phold run`。
4. **全阶段透传取消与终态保护**
   - `run_blast_cli`、`run_checkv_quality`、`scan_defense_and_antidefense`、`BuiltinAnnotator`、`FunctionalAssigner`、`DeepSafetyAuditor` 与 6 个注释引擎全面接入 `CancellationToken` / `cancel_event`；
   - `AnnotationPipeline` 取消时直接向上传播 `TaskCancelledError`，不降级、不跑下游库、不落库 `failed`/`completed`；
   - `AnnotationDB.mark_completed` / `mark_failed` 增加 `AND status != 'cancelled'` 终态守卫；
   - `BasePausableSerialQueue` 补充 `is_cancelled()`，`AnnotationManager` 补齐出队竞态双检、单任务协程取消（区分 `asyncio.current_task().cancelling()` 避免吞掉 `stop_workers()` 关闭信号）与异步取消接口 `cancel_task_async()`；`/api/analysis/annotation/{task_id}/cancel` 改为异步调用并返回标准 `success` + `status` 契约。
5. **前端状态收敛修复（`src/web-next/src/views/Analysis/modules/annotation/composables/useAnnotation.ts`）**
   - `loadTaskResult()` 优先锁定 `cancelled` / `failed` 终态，不再被残余 `features` 改写为 `completed`；
   - `cancelTask()` 增加并发防重入与即时提示文案；`onPollTick` 补齐 `cancelled` 终态同步。

## 4. 验证结果

- **后端定向与底座回归测试**：15 个测试文件（含新增 `tests/test_annotation_cancel_immediate.py` 8 项端到端与真实慢子进程强杀用例）全部通过：`114 passed`；
- **后端静态与类型门禁**：`ruff check` 0 错误；`pyright -p pyrightconfig.ci.json` 与修改文件定向 `pyright` 均 0 错误；
- **前端测试、Lint 与构建**：Vitest 3 个套件 `15 passed`（含取消态带残余 `features` 加载回归用例）、`npm run lint` 0 错误、`npm run build` (`vue-tsc -b && vite build`) 构建通过。
