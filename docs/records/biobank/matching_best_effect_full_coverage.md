# 配型谱统一为始终最优最大覆盖推荐（支持 ≥2 / ≥3 / ≥4 分底线）留档

## 1. 背景与目标
- 彻底移除旧版「按最低阈值最简覆盖」推荐模式与模式切换按钮。
- 前后端统一**始终按最优效果最大覆盖算法推荐**：
  1. 仅按点滴裂解分（`CL=5 > +++=4 > ++=3 > +=2`）计算，忽略 EOP 等尚不完整字段；
  2. 支持在 **`≥2分 (+)`**、**`≥3分 (++)`**、**`≥4分 (+++)`** 三个底线档位间直接切换，严格舍弃低于所选底线的数据；
  3. 对每株达到底线的宿主，要求推荐组合中必须至少有一株噬菌体命中其全库最高分；
  4. 不设株数上限，拉出全量清单，附带分档统计、同最高分可平替株及一键复制全量清单（TSV）。

## 2. 主要改动
- 后端 [matching_analytics.py](../../../src/backend/services/biobank/matching_analytics.py)：
  - 新增 `BEST_EFFECT_SCORE_FLOORS = (2, 3, 4)`；
  - `compute_coverage_and_set_cover()` 不再运行旧版最简覆盖算法，统一返回 `best_effect_sets`（键 `"2"` / `"3"` / `"4"`）、`best_effect_set`（默认 `"2"`）以及对齐当前 `min_lysis_score`（下限 2）的 `recommended_set`。
- 前端 [biobankMatching.ts](../../../src/web-next/src/bridge/domains/biobankMatching.ts)：`CoverageReportResponse` 增加 `best_effect_sets?: Record<string, BestEffectSetReport>`，移除无用的 `upgraded_host_count` 字段。
- 前端 [CoverageAndBridgePanel.vue](../../../src/web-next/src/views/Strain/modules/matching/components/CoverageAndBridgePanel.vue)：
  - 移除「按最低阈值最简覆盖 / 最佳效果全覆盖」切换按钮，默认直接展示最优最大覆盖结果；
  - 在「推荐噬菌体组合（最优最大覆盖）」标题右侧提供 `≥2分 (+)` / `≥3分 (++)` / `≥4分 (+++)` 切换按钮组，顶部「应用范围」修改最低裂解分时自动对齐对应底线（夹在 2~4）；
  - 分档芯片、难治门槛、规则简注、空态提示与「复制全量清单」均随所选底线实时切换。
- 测试：[test_biobank_matching_analytics.py](../../../tests/test_biobank_matching_analytics.py) 与 [matchingModule.test.ts](../../../src/web-next/src/views/Strain/__tests__/matchingModule.test.ts)。

## 3. 验证记录
- 后端：
  - `ruff check src/backend/services/biobank/matching_analytics.py tests/test_biobank_matching_analytics.py`：`All checks passed!`
  - `.\.venv\Scripts\pyright.exe -p pyrightconfig.ci.json`：`0 errors, 0 warnings, 0 informations`
  - `pytest -m offline tests/test_biobank_matching_analytics.py tests/test_biobank_matching_and_archive.py tests/test_biobank_matching_storage_and_consensus.py tests/test_repo_hygiene.py -q`：`37 passed in 10.04s`
- 前端：
  - `npx vitest run src/views/Strain/__tests__/matchingModule.test.ts src/views/Strain/__tests__/coverageAndBridgePanel.test.ts src/views/Strain/__tests__/customCoverageSimulator.test.ts`：`18 passed`
  - `npm run lint`：0 error
  - `npm run build`（`vue-tsc -b && vite build`）：`built in 18.34s`，0 error
- 真实本地库只读自检（全库 164 株宿主）：
  - `≥2分`：覆盖 123/164（75.0%），全量 15 株噬菌体，均分 2.99，分档 `4分:38 / 3分:46 / 2分:39`，难治 41 株；
  - `≥3分`：覆盖 84/164（51.22%），全量 14 株噬菌体，均分 3.45，分档 `4分:38 / 3分:46`，难治 80 株；
  - `≥4分`：覆盖 38/164（23.17%），全量 9 株噬菌体，均分 4.0，分档 `4分:38`，难治 126 株。
