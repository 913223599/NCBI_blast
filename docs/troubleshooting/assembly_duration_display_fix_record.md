# 基因组拼接耗时显示异常（仅显示“完成”）排查与全链路修复记录（v2.7.166）

日期：2026-12-29

本文档记录「基因组拼接」结果看板顶部元数据栏耗时项异常显示为“耗时: 完成”的根因定位、全链路修复方案与回归验收结果。

## 1. 现象与根因

界面结果栏在已完成任务的元数据行展示 `耗时: 完成`，排查前后端全链路定位到三处级联原因：

1. **后端任务完结未写入 `duration_seconds`**：`src/assembly/manager.py` 在流水线完成时仅调用 `update_task_progress` 与 `update_task_metrics`，未调用 `AssemblyDB.finalize_task`，导致 `database/assembly.db` 中所有已完成任务的 `duration_seconds` 列均为 `NULL`。此外，原 `finalize_task` 使用 `now - created_at` 估算耗时，在任务排队等待场景下会把等待时长混计为拼接耗时。
2. **历史任务未从产物 manifest 回填耗时**：NGCS（短读/长读/混合）与 SPAdes 均已将真实耗时写入 `assembly_manifest.json`（或 `hybrid_assembly_manifest.json` / `assembly_stats.json`），但 `src/backend/services/assembly_metrics_service.py` 在历史自愈与结果拼装时均未读取回填，且 `build_assembly_result_payload` 对 `NULL` 透传 `None`；同时历史查看触发 `update_task_metrics` 会刷新 `updated_at`，不能用 `updated_at - created_at` 推算耗时。
3. **前端状态同步漏字段且兜底文案有误**：
   - `src/web-next/src/views/Assembly/composables/useAssembly.ts` 在 `loadTaskResult`、WebSocket 终态事件处理与历史自愈分支中未同步 `duration_seconds`。
   - `src/web-next/src/views/Assembly/components/AssemblyResults.vue` 仅读取 `task.duration_seconds`（未回退 `result.duration_seconds`），且在值为空时兜底渲染 `t('assembly.results.done')`（“完成”），同时仅支持整数秒格式化。

## 2. 修复内容

### 2.1 后端计时、持久化与历史自愈

- `src/core/assembly_db.py`：
  - 扩展 `finalize_task()` 支持显式传入 `duration_seconds` 与 `last_step`，原子写入终态状态、结果摘要与精确耗时，未显式传参时保留 `now - created_at` 兼容回退。
  - 新增 `update_task_duration()` 专用于历史任务耗时回填，仅更新 `duration_seconds` 列而不篡改 `updated_at`。
  - `update_task_metrics()` 增加可选 `duration_seconds` 参数。
- `src/assembly/manager.py`：
  - 在 `run_pipeline()` 实际启动执行时使用 `time.monotonic()` 计时，剔除队列等待时间；若步骤命中缓存瞬时跳过则复用 manifest 记录耗时。
  - 组装完成时改由 `assembly_db.finalize_task()` 原子落库，并在 WebSocket `assembly_progress` 终态广播和返回值中附带 `duration_seconds`。
- `src/assembly/steps/assembler.py` 与 `src/assembly/spades/runner.py`：
  - 解析 manifest 与返回 SPAdes 组装指标时透传 `duration_seconds`。
- `src/backend/services/assembly_metrics_service.py`：
  - 新增 `_coerce_positive_duration`、`_resolve_manifest_duration` 与 `_heal_task_duration`。
  - 在 `heal_assembly_history_items()` 和 `build_assembly_result_payload()` 中，当数据库缺失耗时时自动从 `assembly_manifest.json` / `hybrid_assembly_manifest.json` / `assembly_stats.json` 回填真实耗时并写回数据库；无真实记录时返回 `None`，严禁伪造数值。

### 2.2 前端状态同步与展示格式化

- `src/web-next/src/views/Assembly/types.ts`：将 `AssemblyTaskItem.duration_seconds` 与 `AssemblyResultData.duration_seconds` 类型放宽为 `number | null`。
- `src/web-next/src/views/Assembly/composables/useAssembly.ts`：在 `loadTaskResult`、WS `assembly_progress` 终态事件及 `applyTaskHeal` 中补齐 `duration_seconds` 同步。
- `src/web-next/src/views/Assembly/components/AssemblyResults.vue`：
  - 优先读取 `result.duration_seconds` 并回退 `task.duration_seconds`。
  - 增加分层时长格式化（`< 0.1s` / 亚秒 1 位小数 / 秒 / `Xm Ys` / `Xh Ym Zs`），`title` 属性展示精确秒数；缺失耗时时展示占位符 `--`，不再显示“完成”。

## 3. 回归验证

- **新增离线回归测试**：
  - 后端 `tests/test_assembly_duration.py`（5 项）：覆盖 `AssemblyDB` 显式耗时与不篡改 `updated_at` 回填、`AssemblyManager` 剔除排队等待与缓存沿用 manifest、历史列表与结果接口自动自愈及无 manifest 时不伪造、`AssemblerStep` manifest 耗时提取。
  - 前端 `src/web-next/src/views/Assembly/__tests__/assemblyDuration.test.ts`（3 项）：覆盖多量级时长格式化、缺失时展示 `--` 不出现“完成/Done”、以及 `useAssembly` 结果加载与 WS 终态同步。
- **定向质量门禁**：
  - 后端 Pytest 关联测试与仓库守卫测试 `85 passed`。
  - `ruff check` 与 `pyright`（`pyrightconfig.ci.json` 及本次改动全部 Python 文件）均 `0 errors, 0 warnings`。
  - 前端 Vitest 5 个关联测试套件（16 项用例）、ESLint、`vue-tsc -b` 与 `vite build` 全部通过。
