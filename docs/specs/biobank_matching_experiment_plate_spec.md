# 菌株-噬菌体配型谱「实验-板-点位」录入模型规范

> 适用范围：`/strain/matching`（[MatchingModule.vue](../../src/web-next/src/views/Strain/modules/matching/MatchingModule.vue)）配型谱录入动线重构。
> 目标：把「点样平板读数 → 录入」从逐格开抽屉，改为「按实验设计板 → 按板读数 → 整板一次提交」，并让实验可断点续录、可复核、可追溯到具体平板与点位。

## 1. 背景与问题

现状的配型矩阵是**事后统计视图**：行列由已有测定记录反推（[matching_analytics.py](../../src/backend/services/biobank/matching_analytics.py):410-421），未测过的组合不出现，单元格是 `<button>`，点击后打开侧滑抽屉逐条填写（[MatchingMatrixGrid.vue](../../src/web-next/src/views/Strain/modules/matching/components/MatchingMatrixGrid.vue):459-478、[AssayCellDrawer.vue](../../src/web-next/src/views/Strain/modules/matching/components/AssayCellDrawer.vue)）。

由此产生的问题：
1. 没有「板」这一层，无法先把一块平板的点位摆出来再填，只能一格一格点。
2. 每格重复填写日期、操作员、方法等不变信息。
3. 后端 `POST /api/biobank/matching/assays/batch` 本就支持数组批量（[biobank_matching.py](../../src/backend/routes/biobank_matching.py):176），前端每次只提交 1 条。
4. 数据无法回答「这条读数来自哪块板、哪个点位、哪次实验」。

## 2. 术语与层级

| 层级 | 定义 | 载体 |
|---|---|---|
| 实验 | 一次配型实验：命名、方法、宿主集合、噬菌体集合、板型与容量 | `matching_panels`（复用并扩展） |
| 板 | 一块物理平板：**一个宿主菌** + 该宿主上点样的一组噬菌体 | `matching_plates` |
| 点位 | 平板上的一个点滴位置（**不称「孔」**，避免与 96 孔板混淆） | `matching_plate_wells` |
| 读数 | 一个点位的裂解判读结果 | `phage_host_assays` + `plate_id`/`well_label` |

## 3. 业务规则（R1–R9）

- **R1 轴向**：默认「一板一宿主，板上多点噬菌体」；一次实验为宿主集合 × 噬菌体集合的正交组合。`axis` 字段预留，取 `phage_per_plate` 时整体转置。
- **R2 板型**：方皿与圆皿都支持，**两者都用「行 × 列」网格布点**（圆皿只是把同一张网格等比缩放进圆内，便于按行列读数与复述）。预设：方皿 36 点（6×6）、方皿 80 点（8×10）、圆皿 24 点（4×6）。
- **R3 板数**：`板数 = |宿主| × ceil(|噬菌体| / 每板容量) × 复孔数`。向导最后一步必须显示该总数与总点位数，供用户确认规模。
- **R4 复孔**：默认 `replicate_count = 1`；偶尔需要时在实验级设置，按复孔生成独立成套板（不复用同一板上的同一格）。
- **R5 板号**：`实验短码-宿主编号-分板号[-R复孔号]`，例如 `E1209-HJBV0001-01`、复孔为 `E1209-HJBV0001-01-R2`。实验短码默认 `E{MMDD}`（如 `E1209`，来自实验日期），宿主片段取宿主样本编号并把空白/斜杠等替换为 `-`；分板号从 01 起、补零两位。
- **R6 读数默认值**：进入某板后全部点位默认标为 `-`（无裂解），只改阳性格；允许「整板全阴」一键保存（全阴是合法结果，必须落库）。
- **R7 提交粒度**：以**板**为单位一次提交（一条 batch 请求），提交后仍可回改。
- **R8 唯一性**：读数按 `(实验, 板, 点位)` 定位唯一，重录即覆盖；复孔由独立板承载，不依赖「同格多条」表达。
- **R9 作废**：污染/打翻的板置 `status='void'`，其读数保留但不参与矩阵与覆盖率统计。
- **R10 顺序两层**：① 模板顺序——实验设计里选 `row / col / serpentine`（蛇形）或自定义 `point_order`（标签序列），决定「哪个点位分到哪个噬菌体」；② 单板顺序——在读数页「点位编辑」里用 ↑/↓ 改写该板 `well_index`，只影响这一块板。
- **R13 板图编辑器交互**：拖拽必须显式选模式，避免「交换还是插入」歧义——`插入`（拖到点位左/右插入）、`交换`（拖到点位上互换位置）、`自由摆放`（拖到画布空白处设置坐标，`row/col` 置空）。模板模式可插入/删除**占位孔**（`placeholder=true`）：保留物理位置、不分配噬菌体、不占用每板可用点位数；占位孔并入所在行后整行重新等距排布，与同排孔对齐不重叠；「重置位置」把所有孔恢复为规则网格。
- **R14 板唯一键**：`matching_plates` 按 `(panel_id, host_strain_id, block_index, replicate_index)` 唯一，`host_strain_id` 缺失时才退回 `host_name`；旧库首次初始化会自动重建表移除旧的「按宿主名称唯一」约束，避免重名宿主在生成板时被静默合并。生成接口额外返回 `saved_plates`，落库数与请求数不一致时带 `warning`。
- **R11 单点异常**：点位可置 `well_status='void'`（污染孔/双斑）并写备注，跳过该点位读数、不产生测定记录，不影响整板。
- **R12 孔位可读性**：读数页点位默认显示「等级 + 噬菌体编号 + 孔位」，并可展开「孔位对照」表（孔位 → 噬菌体 → 当前等级）与「判读参照」图卡。

## 4. 布局模板与坐标规范

### 4.1 坐标

- 归一化坐标：`pos_x`、`pos_y` ∈ `[0,1]`，原点在左上，`y` 向下。
- 落库存 `well_label`、`well_index`、`pos_x`、`pos_y`，以及 `row`/`col`（方皿与圆皿都有行列坐标，圆皿网格被压缩后仍保留行列语义）。
- 坐标仅用于**重绘布局与打印工作单**，不参与业务判定。
- **方位锚（notch）**：布局预览与读数页绘制固定方位标记，读数前对齐该锚点。镜像只影响显示，不改变落库坐标。

### 4.2 方皿（square）

1. 预设 `36 → 6×6`、`80 → 8×10`；其它数量按「空位惩罚 + 长宽比偏差」评分取最优网格（`score = 空位数×0.5 + |ln(cols/rows)|`），避免 7 个点排成 1×7 这类极端长条。
2. **支持逐行点数**：用户可直接指定行数并逐行填点数，例如 `[6, 8, 4]`；每行内部按该行点数等距分布（行内 `x = 0.1 + (col+0.5)/n_row*0.8`），行间等距。
3. 有效区为归一化的 `[0.1, 0.9]`：`y = 0.1 + (row+0.5)/rows*0.8`。
4. `well_label = 行字母 + 列号`（`A1`、`H10`…）；行内 `well_index` 从左到右连续编号，实际指派顺序由 `fill_order` 决定。

### 4.3 圆皿（round）

1. 复用方皿的同一套网格算法（同样的行数、列数与编号规则，**并支持同样的逐行不等长点数**），不再使用同心环布点——环状布点难以按行列复述，读数时容易对不上点位。
2. 生成网格后计算各点相对皿心的最大距离，若超过 `0.45`（`0.5` 为皿边）则整体等比缩放到 `0.45`，保证所有点位落在圆内且保持矩形排布的均匀间距。
3. 缩放比例低于 `0.85` 时给出「圆皿内网格被明显压缩，建议减少每板点位数」的告警。
4. 预设校验：圆皿 24 点 → 4 行 × 6 列，网格外接半径约 0.44，无需压缩。

### 4.4 视图变换（D4）

读数页与布局页支持 4 种旋转（0/90/180/270）× 是否镜像，共 8 种视图；仅用于显示与录入映射，**不写回点位坐标**；板级 `orientation_json` 记录用户偏好。

### 4.5 算法单实现

布局生成只在前端实现一次：`src/web-next/src/utils/plateLayout.ts`（`generateSquareLayout` / `generateRoundLayout` / `transformPoints`），生成结果整体写入 `layout_json`。后端**只校验**（点位数与容量一致、`well_label` 唯一、坐标在 `[0,1]`），不重复实现算法，避免双份漂移。`layout_json` 同时携带实验范围：`{ shape, capacity, points[], scope: { hosts[], phages[], axis } }`，供重开向导时回显选中项。

## 5. 数据模型

复用 `matching_panels` 承载「实验」，沿用 [schema.py](../../src/backend/services/biobank/schema.py):18-56 的幂等 `ALTER TABLE` 迁移模式，不新建并行的 experiments 表。

```sql
-- 1) matching_panels 幂等追加列
ALTER TABLE matching_panels ADD COLUMN experiment_code TEXT;              -- E1209-01
ALTER TABLE matching_panels ADD COLUMN dish_shape TEXT DEFAULT 'square';  -- square | round
ALTER TABLE matching_panels ADD COLUMN plate_capacity INTEGER DEFAULT 36;
ALTER TABLE matching_panels ADD COLUMN layout_json TEXT;                  -- 模板几何 points[]
ALTER TABLE matching_panels ADD COLUMN fill_order TEXT DEFAULT 'row';     -- row | col
ALTER TABLE matching_panels ADD COLUMN axis TEXT DEFAULT 'host_per_plate';
ALTER TABLE matching_panels ADD COLUMN replicate_count INTEGER DEFAULT 1;
ALTER TABLE matching_panels ADD COLUMN status TEXT DEFAULT 'draft';       -- draft|designed|reading|done
ALTER TABLE matching_panels ADD COLUMN operator TEXT;
ALTER TABLE matching_panels ADD COLUMN assay_date TEXT;

-- 2) 板
CREATE TABLE IF NOT EXISTS matching_plates (
    id              TEXT PRIMARY KEY,
    panel_id        TEXT NOT NULL,
    plate_no        TEXT NOT NULL,           -- E1209-HJBV0001-01
    host_strain_id  TEXT,
    host_name       TEXT NOT NULL,
    host_species    TEXT,
    block_index     INTEGER NOT NULL DEFAULT 1,
    replicate_index INTEGER NOT NULL DEFAULT 1,
    capacity        INTEGER NOT NULL,
    layout_json     TEXT NOT NULL,
    orientation_json TEXT,
    status          TEXT NOT NULL DEFAULT 'designed',  -- designed|spotted|read|void
    spotted_at      TEXT,
    read_at         TEXT,
    notes           TEXT,
    created_at      TEXT,
    updated_at      TEXT,
    UNIQUE(panel_id, host_name, block_index, replicate_index)
);
CREATE INDEX IF NOT EXISTS idx_mp_panel ON matching_plates(panel_id);

-- 3) 点位
CREATE TABLE IF NOT EXISTS matching_plate_wells (
    id              TEXT PRIMARY KEY,
    plate_id        TEXT NOT NULL,
    well_label      TEXT NOT NULL,
    well_index      INTEGER NOT NULL,
    row             INTEGER,                 -- 方皿网格；圆皿 NULL
    col             INTEGER,
    pos_x           REAL NOT NULL,
    pos_y           REAL NOT NULL,
    phage_sample_id TEXT,
    phage_name      TEXT,
    created_at      TEXT,
    updated_at      TEXT,
    UNIQUE(plate_id, well_label)
);
CREATE INDEX IF NOT EXISTS idx_mpw_plate ON matching_plate_wells(plate_id);

-- 4) 读数溯源列
ALTER TABLE phage_host_assays ADD COLUMN plate_id TEXT;
ALTER TABLE phage_host_assays ADD COLUMN well_label TEXT;
CREATE INDEX IF NOT EXISTS idx_pha_plate_well ON phage_host_assays(plate_id, well_label);
```

约束：

- `layout_json` 结构 `{ "shape": "square|round", "capacity": 36, "points": [{ "label": "A1", "index": 0, "row": 0, "col": 0, "x": 0.1667, "y": 0.1667 }], "scope": { "hosts": [], "phages": [], "axis": "host_per_plate" } }`。
- 旧 panel 的 `layout_json` 为空 → 视为「自由录入模式」，前端走现有动线，矩阵与在线同步行为不变（**零数据迁移**）。
- `phage_host_assays.plate_id` 为空的记录（历史数据、在线表格导入、`LysisLinkDialog` 从台账登记）继续合法存在，只是不参与板级进度统计。

## 6. API 契约

沿用 `router = APIRouter(prefix="/api/biobank")` 与薄路由规范（路由层不导入 `api_server`，业务落 `services/biobank/`）。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/matching/experiments/preview` | 传宿主数、噬菌体数、容量、复孔数 → 返回板数、总点位数、每板分段方案，**不落库** |
| POST | `/panels/{panel_id}/plates/generate` | 保存实验设计（板型/容量/排布/范围/复孔，写入 `layout_json` 与面板列）并幂等生成板与点位；**未录读数且点位未被手工调整**（`layout_locked=0`）的已有板会按最新顺序重建，已有读数或手工调过点位的板保留 |
| GET | `/panels/{panel_id}/plates` | 板列表（含点位指派数、已读数与状态） |
| GET | `/plates/{plate_id}` | 单板详情（含 wells 与已存读数） |
| PUT | `/plates/{plate_id}/wells` | 批量改写点位绑定（交换、重排、手工指定），全量覆盖式提交 |
| POST | `/plates/{plate_id}/readings` | 整板读数提交 → 内部复用 `upsert_assays_batch` 并写 `plate_id`/`well_label`；按点位定位覆盖 |
| POST | `/plates/{plate_id}/void` | 整板作废（`status='void'`，读数保留但不进统计） |
| GET | `/panels/{panel_id}/worksheet.xlsx` | 点样工作单（阶段 2，未实现） |

作废语义落在数据层：`MatchingStore.list_assays()` 默认附加 `plate_id NOT IN (SELECT id FROM matching_plates WHERE status='void')`，因此矩阵、覆盖率、明细查询自动排除作废板；需要追溯时传 `include_void_plates=True`。

返回统一 `{ success, ... }`，复用现有 `broadcaster.broadcast("data_updated", {"module": "biobank_matching"})` 通知（见 [biobank_matching.py](../../src/backend/routes/biobank_matching.py):186）。

## 7. 前端动线

### 7.1 Tab 结构（在现页内扩展，不新增页面）

1. **实验设计**（`实验设计`，已落地）：紧凑双栏——左栏范围选择、右栏实验信息/板型/预演，窄屏自动单栏
   - Step 0（仅当未选实验时）：直接命名并创建实验，创建后自动选中；
   - Step 1 实验信息：实验短码（默认 `E{MMDD}-{面板尾号}`）、日期、操作员；
   - Step 2 菌株/噬菌体范围：按台账 `sampleType` 拆分宿主（Bacteria）与噬菌体（Phage），支持
     **属表多选与种细分**（下拉按属码列出 `SMBS · 肠道沙门氏菌/沙门氏菌（19）`，勾选属＝整属；展开「细分」可按种/物种多选，选种时自动取消该属勾选避免重复表达；属码优先取台账 `codeGenus`，缺失时取编号前缀：`SMPS0001 → SMPS`、`HJBV0001 → HJBV`，因此「沙门氏菌」与「肠道沙门氏菌」落在同一个 SMBS/SMPS 组内）、整属选中、
     **编号区间**（`HJBV0001-HJBV0012`、`HJBV0001-12`、`A~B`、`A 至 B`，回车即选中区间内全部样本，替换当前选择）、
     **拖拽框选**（从空白处起拖＝追加；从已选中样本上起拖＝取消该矩形内已选项，支持反复框选纠错）、关键词检索、全选筛选、清空；
   - Step 3 板型与排布：方皿/圆皿（两者都按行列布点）、预设点数或**自定义行数 + 逐行点数**（如第一行 6 个、第二行 8 个）、行优先/列优先/蛇形、复孔数、点位预览与方位锚；**「在板图上拖拽调整点位顺序」**弹出整板编辑器：先选「插入 / 交换 / 自由摆放」模式再拖拽（插入有左右竖线标记、交换有红圈提示、自由摆放显示落点虚影），可输入序号移动、内置行/列/蛇形/反转/重置预设，并可在选中位置**插入或删除占位孔**；
   - Step 4 规模预演：平板总数/点位总数/每宿主分段/末板点样数，确认后生成实验板。
2. **板读数录入**（`板读数录入`，已落地）：左侧板列表（板号 · 宿主 · 状态 · 进度），右侧点阵
   - 板列表独立滚动、全部/未读/已读筛选固定在列表上方不遮挡；窄屏下列表转为横向可滑卡片；
   - 默认全阴底稿，只改阳性点位；六键等级 `CL/+++/++/+/±/-`（映射复用 [lysisGrading.ts](../../src/web-next/src/utils/lysisGrading.ts):30-36）；
   - **录入序列按视觉顺序**（旋转/镜像后同样从左到右、从上到下），只纳入已指派噬菌体的点位，空孔自动跳过；
   - 键盘：`0–5` 给当前点位赋值并跳到下一个未读点位（录到本板最后一点即停住，不再向后跳空孔）、方向键移动、`Enter` 跳到下一未读点位、**本板录完后 `Enter` 先提交本板再进入下一板**（有覆盖冲突会先弹确认，取消则停留当前板）、`Space` 整板全阴、`Ctrl+Enter` 提交；
   - **朝向防错**：顶部显示「视向：正面/反面 · 旋转角度 · 左上锚点编号 · 当前点位」，画布左上角固定方位锚标签，右上角标「↑ 上」；按钮为「旋转 90° / 翻到反面 / 重置回正面」（已在正面 0° 时重置按钮置灰）；
   - 录完提示条显示「本板 N 个点位已录完 · 保存并进入下一板（下一板板号）」；
   - **孔位可读性**：点位默认显示「等级 + 噬菌体编号 + 孔位」，可一键隐藏噬菌体；「孔位对照」表列出孔位 → 噬菌体 → 当前等级并可点击定位；「判读参照」给出 CL/+++/++/+/±/- 六级标准与判读要点；
   - **点位编辑**：点「在板图上拖拽调整顺序」打开同一套板图编辑器（会显示每个点位已绑定的噬菌体），应用后立即写回本板 `well_index`；勾选「异常」并填写原因写回 `well_status`/`notes`，只影响本板。
   - 点选调色板后再点点位＝按画笔落值；未选调色板时点击只切换焦点，避免误写；
   - 整板作废、丢弃未保存；整板一次提交，回显新增/更新/跳过。
3. **二维配型矩阵**：热图视图保留；宿主物种筛选按**属表归类多选**（SMBS 等属码下细分物种，选中属=整属），后端 host_species 支持逗号分隔多物种；列头附带属码信息；**未启用行/列聚类时，噬菌体与宿主均按编号自然顺序排列**（SMPS0002 在 SMPS0010 之前），启用聚类时按 UPGMA 顺序。
4. **实验明细与曲线**（保留）：后续增加 `板号 / 点位` 两列。
5. **覆盖度与基因组关联**（保留）：无需改动。

布局断点：`≥1600px` 设计页左栏 1.55fr、样本列表可到 760px 高；读数点阵固定上限 500px（居中，避免大面积空白）；`>1180px` 设计页双栏、读数页「板列表 + 点阵 + 调色板」三块并列；`≤1180px` 依次降为单栏、板列表横滑、调色板 6 列；`≤720px` 范围列表单列、预演指标 2 列。

### 7.2 兼容

- 在线表格双工作表同步（[MatchingOnlineSyncBar.vue](../../src/web-next/src/views/Strain/modules/matching/components/MatchingOnlineSyncBar.vue)）与 `LysisLinkDialog` 登记路径保持可用；两者写入的读数 `plate_id` 为空，不阻塞。
- 覆盖率、热图、Figure Studio 导出无需改动，自动获得按实验过滤能力。

## 8. 校验与异常

| 场景 | 处理 |
|---|---|
| 容量与实际物理板不符 | 容量 > 24 时提示点位间距不足风险；圆皿网格压缩比 <0.85 时提示减少点数 |
| 噬菌体数不能整除容量 | 末板留空点位，标「空孔」，读数接口跳过空点位 |
| 点位重复绑定同一噬菌体 | 阶段 1 不拦截（可能是刻意的双点确认）；绑定接口只校验 `well_label` 存在且唯一 |
| 单点异常/双斑 | `well_status='void'` + 备注；读数接口跳过该点，不生成测定记录，整板与其它点位不受影响 |
| 编号区间写错 | 解析失败提示 `HJBV0001-HJBV0012` 示例；编号本身含 `-` 时改用 `~` 分隔 |
| 读数后交换点位 | 后端 `PUT /plates/{id}/wells` 允许全量改写；前端交互与二次确认放阶段 2 |
| 整板作废 | 置 `void`，矩阵与覆盖率排除，明细保留 |
| 重复提交 | 按 `(plate_id, well_label)` 定位覆盖，天然幂等 |
| 在线表回流（拉取） | 按 `external_row_key` → **实验内** `(噬菌体, 宿主, 复孔)` → 实验内名称兜底顺序匹配；命中板录入记录时只更新读数、保留 `plate_id/well_label/source_type`；同实验内出现重复键时跳过并计入 `ambiguous_duplicate`，不再新增重复行；未指定实验时仅按实体 ID 强匹配，避免跨实验按名称误覆盖 |
| 覆盖已有读数（保存） | 整板提交/单条编辑时，若该点位已有读数且等级/评分/EOP 发生变化，先弹出「孔位 · 噬菌体：旧值 → 新值」清单，用户确认后才覆盖；值相同不打扰 |
| 推送时远端有其它实验 | 推送前扫描远端明细表的「所属面板」，若存在非当前实验的行，返回 `remote_conflict / conflict_scope=other_panel` 并提示将覆盖哪些实验，确认后才整表重写；`force_overwrite` 跳过该拦截 |
| 拉取前预检 | 「从在线表格拉取同步」先用 `sync/preview` 统计 `field_changed`，非 0 时列出行并提示「拉取将用远端值覆盖本地」，确认后才执行；预检失败不阻塞拉取 |

## 9. 测试清单

后端（`tests/test_biobank_matching_plates.py`，8 例）：

- 规模推算与 `preview_plan` 一致（30×82÷36 → 90 块板）；空范围与复孔倍率正确。
- `generate_plates` 板号/分段/空孔分布正确，二次调用幂等且不覆盖用户已编辑的点位绑定。
- 非法布局（空点位、重号、坐标越界）与缺失范围、缺失面板分别抛 `ValueError` / `LookupError`。
- 圆皿点位同样带 `row/col`（网格压缩进圆内），坐标落在 `[0,1]`。
- 整板读数按 `(plate_id, well_label)` 覆盖而非新增，空孔跳过，`plate_id`/`well_label` 溯源正确。
- 作废板拒绝提交读数，且不出现在矩阵与明细（`include_void_plates=True` 可追溯）。
- 路由冒烟：preview → generate → list → get → wells → readings → void，404/400 分支覆盖。

前端（vitest）：

- [plateLayout.test.ts](../../src/web-next/src/utils/__tests__/plateLayout.test.ts)：方皿 36（6×6）/80（8×10）、圆皿 24（4×6 内嵌圆内）/7（3×3）/96（8×12）、**逐行不等长（6+8）与非法行告警**、8 种视图变换可逆性、**视觉顺序（旋转/镜像后从左到右、从上到下）**、**上下移动按最近 x 落行**、填充顺序、板数估算。
- [matchingPlateReading.test.ts](../../src/web-next/src/views/Strain/__tests__/matchingPlateReading.test.ts)：读数回显、从首个未读点位开始赋值并跳点、空孔跳过、录完提示、**Enter 进入下一板**、整板全阴后提交（跳过空孔、带日期/操作员）、画笔落值、未选画笔不误写、**孔位对照/判读参照**、**点位顺序与异常标记保存**、**孔位显示噬菌体编号**。
- [matchingExperimentDesign.test.ts](../../src/web-next/src/views/Strain/__tests__/matchingExperimentDesign.test.ts)：台账样本类型拆分、规模预演、**逐行点数（6+8）**、生成请求载荷、**蛇形填充与自定义 point_order**、未选面板时创建并切换、编号区间选中（含简写）、拖拽框选、**属分组与整属选中**、**再次框选取消选择**。

## 10. 分期与验收

| 阶段 | 内容 | 状态 |
|---|---|---|
| 1 | 实验向导 + 板/点位生成 + 整板读数提交 + 作废 | 已落地（`matching_plates` 服务、7 个端点、3 个前端视图、8+25 条测试） |
| 2 | 工作单导出/打印、空孔/交换点位可视化编辑、扫码带出、等级参照图卡 | 待做（`PUT /plates/{id}/wells` 已就绪，缺前端交互） |
| 3 | 本地 xlsx 反向导入布局与读数、矩阵按实验过滤 | 待做 |

阶段 1 验收口径：新建 30 宿主 × 82 噬菌体、容量 36 的实验可一次生成 90 块板；单板 36 点位可全键盘完成读数并一次提交；作废板不影响矩阵统计。

## 11. 未决项

- 复孔是否需要在同一板内做（当前按「独立成套板」处理，`replicate_index` 落在板上）。
- 圆皿超过 37 点时是否允许双层叠放，暂不支持。
- 工作单是否需要同时输出「贴板标签」（复用标签打印模块的 QR 能力）。
- `axis = phage_per_plate`（一噬菌体多宿主）阶段 1 显式拒绝，待板模型支持多宿主后再放开。

