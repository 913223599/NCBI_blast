# 配型谱「实验-板-点位」录入模型阶段 1 研发留档

> 对应规范：[docs/specs/biobank_matching_experiment_plate_spec.md](../../specs/biobank_matching_experiment_plate_spec.md)
> 目标：把「点样平板读数 → 录入」从逐格开抽屉，改为「按实验设计板 → 按板读数 → 整板一次提交」。

## 1. 背景

原配型矩阵是事后统计视图：行列由已有测定反推，未测组合不出现；单元格是按钮，点击开右侧抽屉逐条填写，每格重复输入日期、操作员、方法，一次整板录入动辄上百次操作。后端 `POST /api/biobank/matching/assays/batch` 本就支持数组批量，前端却每次只提交 1 条。

## 2. 本次落地内容

### 2.1 数据层（[schema.py](../../../src/backend/services/biobank/schema.py)）

沿用既有幂等 `ALTER TABLE` 迁移模式，零数据迁移：

- `matching_panels` 追加 10 列：`experiment_code / dish_shape / plate_capacity / layout_json / fill_order / axis / replicate_count / status / operator / assay_date`，使其从「面板」升级为「实验」。
- 新建 `matching_plates`（板：宿主 × 分段 × 复孔，唯一键 `panel_id + host_name + block_index + replicate_index`）与 `matching_plate_wells`（点位：`well_label / well_index / row / col / pos_x / pos_y / phage_sample_id`）。
- `phage_host_assays` 追加 `plate_id` / `well_label` 溯源列与联合索引。
- `clear_biobank_tables` 同步清理板与点位。

### 2.2 存储层（[matching_store.py](../../../src/backend/services/biobank/matching_store.py)）

- 新方法：`list_plates` / `get_plate` / `create_plates`（幂等，已存在板跳过且**不覆盖用户已编辑的点位绑定**）/ `replace_well_bindings` / `set_plate_status` / `get_plate_assay_index`。
- 批量写入增加 `plate_id` / `well_label` 两列；`_prepare_assay_params` 在本次提交未携带溯源字段时**沿用旧值**，避免裂解关联登记等其它写入路径（`INSERT OR REPLACE` 语义）把溯源抹掉。
- `list_assays` 默认排除 `status='void'` 的板，矩阵/覆盖率/明细自动获得作废语义；`include_void_plates=True` 可追溯。

### 2.3 领域服务（[matching_plates.py](../../../src/backend/services/biobank/matching_plates.py)，新增）

- `preview_plan`：板数 `|宿主| × ceil(|噬菌体|/容量) × 复孔数`、末板点样数、容量与间距告警。
- `normalize_layout`：校验板型、点位数量上限（96）、`well_label` 唯一、坐标 `[0,1]`。
- `generate_plates`：保存实验设计（含 `layout.scope` 回显选中范围）+ 按 `fill_order` 铺点位 + 幂等建板。
- `update_wells` / `submit_readings` / `set_plate_void`：整板读数按 `(plate_id, well_label)` 定位覆盖，空孔与作废板跳过。

### 2.4 路由（[biobank_matching.py](../../../src/backend/routes/biobank_matching.py)）

新增 7 个端点，全部走 `run_in_threadpool` + `broadcaster.broadcast("data_updated", {"module": "biobank_matching"})`，错误按 `ValueError→400` / `LookupError→404` 映射。

### 2.5 前端

- [plateLayout.ts](../../../src/web-next/src/utils/plateLayout.ts)（新增）：方皿网格、圆皿同心环、8 种视图变换、填充顺序、板数估算。布局算法只在前端实现一次，后端只校验。
- [ExperimentDesignPanel.vue](../../../src/web-next/src/views/Strain/modules/matching/components/ExperimentDesignPanel.vue)（新增）：Step 0 建实验 → 实验信息 → 宿主/噬菌体范围（按台账 `sampleType` 拆分）→ 板型与排布（方皿 36/80、圆皿 24 预设 + 自定义）→ 规模预演 → 生成。
- [PlateReadingBoard.vue](../../../src/web-next/src/views/Strain/modules/matching/components/PlateReadingBoard.vue)（新增）：板列表 + 点阵 + 六键调色板；默认全阴底稿；`0–5` 赋值跳点、方向键移动、空格整板全阴、`Ctrl+Enter` 提交；视图旋转/镜像、整板作废、丢弃未保存。
- [MatchingModule.vue](../../../src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)：Tab 扩为 `实验设计 / 板读数录入 / 二维配型矩阵 / 实验明细与曲线 / 覆盖度与基因组关联`；空态首选入口改为「新建实验并生成板」，保留单条手工录入。
- 桥接层新增 7 个方法与类型（`MatchingPlateSummary/Detail`、`ExperimentDesignPayload`、`PlateReadingInput` 等），`MatchingAssayItem` 补 `plate_id/well_label`。

## 3. 关键决策

1. **不新建 experiments 表**，直接把 `matching_panels` 升级为实验，避免 panel/experiment 双轨；旧面板 `layout_json` 为空即「自由录入模式」，行为不变。
2. **布局算法单实现**（前端），后端只校验结构，杜绝 TS/Python 双份漂移。
3. **点位标签改为「行字母 + 列号」**（A1/H10），与 96 孔板习惯一致；原先规范写的「列字母 + 行号」已修正。
4. **圆皿 24 点取 8+16**：环半径 `0.42×i/k`、每环点数按半径等比分配，两环弧距相等约 14.8 mm；若按 6+18 分布则内外疏密不均。
5. **作废语义下沉到 `list_assays`**，而不是在每个分析函数里过滤。
6. **`axis=phage_per_plate` 阶段 1 显式拒绝**——板模型当前只有单宿主字段，硬转置会丢信息。

## 4. 验证

```powershell
$env:PYTHONPATH="."; $env:PYTHONUTF8="1"
.\.venv\Scripts\python.exe -m pytest tests/test_biobank_matching_plates.py -q   # 8 passed
.\.venv\Scripts\python.exe -m pytest tests/test_biobank_connectors_and_plugins.py tests/test_biobank_matching_and_archive.py tests/test_biobank_lysis_links.py tests/test_biobank_online_sync_and_scheduler.py tests/test_biobank_preservation_workflow.py tests/test_freezer_occupancy_reconcile.py tests/test_biobank_label_print.py tests/test_biobank_matching_plates.py -q   # 79 passed

Push-Location "src\web-next"
npx vue-tsc -b --pretty false                                                  # 0 error
npx eslint <changed files>                                                     # 0 error
npx vitest run src/utils/__tests__/plateLayout.test.ts src/views/Strain/__tests__/matchingPlateReading.test.ts src/views/Strain/__tests__/matchingExperimentDesign.test.ts   # 25 passed
npx vitest run src/views/Strain/__tests__/ src/components/strain/__tests__/ src/components/strain/list/__tests__/ ... # 116 passed
Pop-Location
```

## 5. 迭代 2：界面密度与选择效率（用户试用反馈）

试用后按四条反馈调整：

1. **信息密度过低**：实验设计页由「四张卡片纵向堆叠」改为**紧凑双栏**（左栏范围选择 / 右栏实验信息+板型+预演），卡片内边距与字号下调，点阵预览缩到 116px；读数页板列表、调色板、按钮同步收紧。
2. **选择样本太慢**：两条范围内新增
   - **编号区间**：`HJBV0001-HJBV0012` / `HJBV0001-12` / `A~B` / `A 至 B`，回车即选中区间内全部样本（替换当前选择，避免误合并）；编号自身含 `-` 时改用 `~`，分隔符优先级已在解析器中处理；
   - **拖拽框选**：在列表上按住拖出矩形，框到的样本追加进选择（`pointerdown/move/up` + `data-record-id` 命中判定，位移 <4px 视作普通点击）。
3. **圆皿不要环形布点**：`generateRoundLayout` 改为复用方皿的「行 × 列」网格，再整体等比压缩到半径 0.45 的圆内（压缩比 <0.85 时提示减少点数）。圆皿 24 点预设改为 4×6；好处是读数可完全按行列复述，点标签从 `1..N` 变为 `A1..D6`。
4. **筛选按钮被遮挡**：板列表改为 `flex:1; min-height:0` 的独立滚动区，筛选条 `flex:0 0 auto` 固定在列表上方；顺带补了窄屏断点（≤1180px 单栏 + 板列表横滑 + 调色板 6 列，≤720px 范围列表单列、预演指标 2 列）。

行标签规则、视图变换、后端契约均未变，故后端零改动；`normalize_layout` 本就接受任意 `label`，无需迁移。

## 5.1 迭代 3：全屏密度、朝向防错与「录完就换板」

第二轮反馈落地：

1. **全屏信息量**：设计页 `≥1600px` 时左栏加宽到 `1.55fr`、样本列表高度改为 `clamp(280px, calc(100vh - 480px), 760px)`、列表列宽缩到 138px；读数点阵上限收敛到 500px 并居中（720px 时点到点之间空白过大）。
2. **创建实验区**：改成左对齐的窄条（`flex-direction: row`），不再是一大片居中空白。
3. **框选可反向**：拖拽起手若落在已选中样本上，本次矩形内已选项会被取消；从空白处起手仍是追加。反复框选可纠错。
4. **录完即换板**：录入序列只含已指派噬菌体的点位（空孔跳过），录到本板最后一点就停住；本板全部录完后显示提示条，`Enter` 直接切到下一块未读板（`plate-done-hint` / `next-plate-btn`）。
5. **按属分组**：`genusOf()` 优先取台账 `codeGenus`，缺失则取编号前缀；属下拉列出「属码 · 物种（数量）」，支持「整属选中」，因此沙门氏菌与肠道沙门氏菌会归到同一 SMBS/SMPS 组。
6. **朝向防错**：读数页顶部显示「视向：正面/反面 · 旋转角度 · 左上锚点 · 当前点位」，画布左上角钉方位锚标签、右上角标「↑ 上」；按钮为「旋转 90° / 翻到反面 / 重置回正面」（正面 0° 时置灰）；孔位标签字号与字重上调。
7. **旋转/镜像后按视觉顺序录入**：新增 `orderPointsForDisplay`，按显示坐标排序得到导航序列，`↑/↓` 使用显示列数，避免转过视图后跳格。

## 5.2 迭代 4：板号规则与逐行点数

1. **板号改成「短码-宿主编号-分板号」**：`E1209-HJBV0001-01`，复孔追加 `-R2`。原实现用「宿主序号」并退化成面板 ID 尾 2 位（出现 `6d` 这类短码），现在实验短码默认 `E{MMDD}`，宿主片段取宿主样本编号（空白/斜杠替换为 `-`）。
2. **逐行点数**：排布从「单一 capacity」改为 `rowCounts[]`，界面提供「行数 + 每行点数」输入，支持第一行 6 个、第二行 8 个这类不等长行；`generateRaggedLayout` 在每行内等距分布，圆皿再把整张不等长网格压进圆内。
3. 读数页 `↑/↓` 改为「按视觉行取最近 x」（`moveVerticalIndex`），逐行不等长时也不会跳错行；`rowCounts` 会随实验设计落库（`layout.points` 的 `row` 分布），重开向导可回显。

## 5.3 迭代 5：异常点位、判读参照、孔位可读性与两级顺序

按用户取舍，阶段 2 只做 2.4（异常点位）与 2.5（判读参照），并追加两项现场需求：

1. **单点异常（2.4）**：`matching_plate_wells` 新增 `well_status`（`normal|void`）与 `notes`；`submit_readings` 跳过异常点位且不生成测定记录，整板与其它点位不受影响；读数页「点位编辑」里可勾选异常并填原因。
2. **判读参照（2.5）**：读数页新增「判读参照」面板，给出 CL/+++/++/+/±/- 六级标准与判读要点（后续可替换为实验室实拍标准图）。
3. **孔位显示噬菌体**：点位圆环改为「等级 + 噬菌体编号 + 孔位」三行，可一键隐藏编号；新增「孔位对照」表（孔位 → 噬菌体 → 当前等级，点击定位）。
4. **两级顺序**：
   - 模板级：`fill_order` 增加 `serpentine`（蛇形往返），并支持自定义 `point_order`（**弹出整板「板图编辑器」**：拖拽点位插入、输入目标序号移动，内置行/列/蛇形/反转/重置预设，并直接显示已选噬菌体按序落到哪个点位；落库到 `layout_json.point_order`），后端 `_order_for_assignment` 优先按 `point_order` 指派；
   - 单板级：读数页「点位编辑」同样复用该板图编辑器（显示每个点位已绑定的噬菌体），应用后立即写回本板 `well_index`。
5. 后端 `update_wells` 支持写回 `well_index/well_status/notes`，并校验状态枚举；`PUT /plates/{id}/wells` 无需新增路由。

## 5.4 迭代 6：在线表回流去重与板溯源保护

问题：板录入的读数推送到腾讯文档后再「拉取」，在线表行不带板号/点位，回流会以新记录写回，与板读数并排存在，造成明细重复（实测一条测定变两条），且可能跨实验按名称误覆盖。

处理（`sync_pipeline._classify_assay_diff` / `_apply_matching_assays`）：

1. 匹配顺序改为 `external_row_key` → **实验内** `(噬菌体实体ID, 宿主实体ID, 复孔)` → 实验内 `(噬菌体名, 宿主名, 复孔)`；不再做跨实验的全局 ID/名称匹配，未指定实验时只允许实体 ID 强匹配。
2. 命中板录入记录（`plate_id` 非空）时走专属 UPDATE：只更新等级/EOP/日期/备注等读数，**不改 `source_type`、`source_connector_id`、`external_row_key` 与板/点位溯源**，避免它被当作连接器数据在远端删除时误清理。
3. 同一实验内出现重复 `(噬菌体, 宿主, 复孔)`（理论上不该出现）时归类为 `skip` 并计入 `ambiguous_duplicate`，不再插入重复行。
4. 新增用例 `tests/test_biobank_matching_online_plate_sync.py`（3 例）：回流更新不重复、跨实验不误命中、重复键跳过。

注意：回流仍不会回填「点位」，即在线表改的是该宿主/噬菌体对应的测定，而不是某个孔位；这是「只提交结果、不带过程」口径下的预期行为。

## 5.5 迭代 7：覆盖前冲突提示（本地保存 / 推送 / 拉取）

按「远端不一定支持行级合并，统一用新值覆盖旧值」的口径，在三处覆盖动作前加提示：

1. **整板读数提交**：保存前对比本板已有读数，若等级发生变化，弹出「孔位 · 噬菌体：旧值 → 新值」清单（最多 12 条 + 总数），确认后才覆盖；值相同不提示。
2. **单条测定编辑**：编辑已有记录且等级/评分/EOP 变化时，同样弹出覆盖确认；保存成功后同步更新基线，避免重复提示。
3. **推送腾讯文档**：远端明细表的「所属面板」列若包含其它实验的行，推送拦截并返回 `remote_conflict / conflict_scope=other_panel`，提示涉及哪些实验、多少行将被覆盖；确认（force_overwrite）后才整表重写。
4. **拉取在线表**：拉取前调用 `sync/preview` 统计 `field_changed`，非 0 时列出行并提示「拉取将用远端值覆盖本地」，确认后才执行；预检失败不阻塞。

新增/更新用例：`tests/test_biobank_matching_online_plate_sync.py`（回流去重）、`test_biobank_matching_online_sync.py::test_push_blocks_when_remote_contains_other_experiment_rows`（跨实验覆盖拦截）、`matchingPlateReading.test.ts`（覆盖确认/相同值不提示）、`matchingModule.test.ts`（单条编辑覆盖确认）。

## 5.6 迭代 8：板图编辑器三模式拖拽 + 自由摆放 + 占位孔

问题：原板图编辑器只有一种拖拽行为（插入），用户分不清是交换还是插入；也无法把点位摆到空白处、不能预留不点样的空孔。

处理：

1. **显式拖拽模式**（顶部模式条）：`插入`（拖到目标点位左/右，显示蓝色竖线插入标记）、`交换`（拖到点位上，目标显示红圈）、`自由摆放`（拖到画布空白处，显示落点虚影并把该点位坐标改到此处，`row/col` 置空）。
2. **自由摆放**只改点位坐标、不改顺序；「行优先/列优先/蛇形/重置」仍只改顺序，互不干扰。
3. **占位孔**：模板模式可「在选中位置插入空孔」「删除选中空孔」；占位孔 `placeholder=true`，保留物理位置但不分配噬菌体，后端 `build_plate_specs` 按「可用点位 = 容量 - 占位孔数」分板并跳过占位孔。
   - 迭代 8 修正：占位孔不再用固定 `+0.04` 偏移斜插，而是并入选中行后**整行重新等距排布**，与同排点位 y 对齐、不重叠；无选中时插入到点位最少的行。
   - 新增「重置位置」：清除自由摆放坐标，把所有孔（含占位孔）恢复为规则网格。
   - 孔位序号改为**固定编号**（按默认行列顺序），拖拽只调整「哪个噬菌体分到哪个孔」，序号 1、2、3 不再随拖拽跳动。
4. **顺序真正下发到读数页**：生成板时 `well_index` 改为「应用后的顺序位次」（此前写的是点位原始 index，导致读数页仍按原始顺序录入）；未读数且未被手工调整过的板在重新生成时按新顺序重建，已录入读数或手工调过点位的板保持不动（`matching_plates.layout_locked`）。
5. **生成后返回设计页数据丢失**：一是已保存实验的 `scope.hosts/phages` 使用 `sample_id` 字段，前端只读 `id` 导致选择清空，改为兼容两者；二是回填行数时触发 `rowCounts` watch，把刚恢复的自定义顺序/点位覆盖清空，增加 `restoringRows` 抑制标记；三是生成后工作台的 `panels` 数组仍是旧对象（layout 为空），切回设计页读到空布局——生成/刷新后改为先 `reloadPanels()` 再刷新数据。
6. **应用顺序后读数页仍原始顺序**：除 `well_index` 位次修复外，设计页「应用顺序」检测到已有实验板时会提示「立即按新顺序重新生成」，确认后自动重新生成（已录读数的板保留原顺序）。
7. **录完回车进下一板丢读数**：此前 `Enter` 只切下一板、不提交，未保存的等级在重新加载后丢失；改为录完按 `Enter` / 点「保存并进入下一板」时先提交本板，覆盖冲突需确认，取消则停留当前板。
8. **属表筛选升级**：宿主/噬菌体候选由单选下拉改为**属表多选 + 种细分**——按属码展示 `SMBS · 肠道沙门氏菌/沙门氏菌（19）`，可多选属；展开「细分」可按种多选，选种自动取消该属勾选；「整属选中」按当前属/种筛选结果批量选中，未选时选中全部。
9. **矩阵/覆盖度/在库统计按属表归类**：三处宿主筛选由「物种单选」改为**属码分组多选**（可勾整属或展开按种多选），后端 host_species 支持逗号分隔；矩阵与覆盖度返回 vailable_species/species_genera/species_host_counts，在库统计表新增「属码」列。
10. **矩阵非聚类自然排序**：uild_matching_matrix 在未启用行/列聚类时，分别按噬菌体编号、宿主编号自然排序（数字感知），聚类开启时保留 UPGMA 顺序；值矩阵与 CSV 同步按排序后的行列渲染。
11. **行聚类可用性确认**：后端 `_apply_upgma_reordering` 在 `cluster_rows=true` 时按欧氏距离重排噬菌体行并返回 `row_newick`，已用三组差异裂解谱验证「行顺序变化且数值随标签对齐」；矩阵工具条在行/列聚类成功返回时显示「已聚类」绿色标签。真实数据只有 4 个噬菌体时，聚类顺序可能与自然顺序一致，属于数据分布结果，不是未生效。
12. **其他设备「选 30 个菌只生成少量板」**：根因是 `matching_plates` 旧唯一约束按 `(panel_id, host_name, ...)`，当宿主记录重名（或缺失编号导致名称相同）时，`INSERT OR IGNORE` 会把其余宿主静默合并到同一块板。修复为按 `host_strain_id` 唯一（缺失才退回名称），旧库自动重建表迁移；同名宿主生成板号自动加序号后缀；生成接口返回 `saved_plates`，少于请求数时前端弹 warning。另加前端保护：已选 ID 在本地台账找不到时先强制刷新，仍缺失则取消生成并提示。
4. 设计页新增 `layoutOverride`：板图编辑器返回的完整点位（含自由坐标与占位孔）会随实验设计一起落库（`layout_json.points`），重新打开可回显；改行数/板型时清除 override。

新增用例：`tests/plateOrderDialog.test.ts`（插入/交换/自由摆放/占位孔/只读模式 5 例）、设计页占位孔进入生成请求 1 例、后端占位孔跳过分配与分板 1 例。

## 6. 遗留（阶段 2/3）

- 工作单导出/打印（2.1 暂缓）、扫码带出编号（2.3 暂缓）、旧板号迁移（2.6 暂缓）。
- 点位拖拽交换与手工改号的前端交互（后端 `PUT /plates/{id}/wells` 已就绪；当前用 ↑/↓ 改顺序、设计页逐项排序）。
- 本地 xlsx 反向导入布局与读数；矩阵按实验过滤。
- 圆皿重叠点位的手工微调（当前只支持整体网格压缩）。
- `phage_per_plate` 轴向。
