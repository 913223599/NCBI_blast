# 斑马 GT820 标签打印系统整合与入库全链路打通记录

本文档记录将独立斑马标签打印系统整合进 NCBI Bio-Station 菌毒种库工作台、移除冗余 Web 服务与二进制大文件，并与保藏入库、台账及样本详情全链路打通的设计与实现细节。

## 1. 迁移范围与精简清理
- **核心引擎迁移**：保留并重构 203 DPI (8 dots/mm) 物理点阵规格 (`LabelSpec`)、双列/单列/多份重复调度 (`LayoutEngine`)、高保真光栅化渲染 (`^GFA`)、ZPL II 指令构建 (`ZplBuilder`)、自增流水与表格导入解析 (`BatchProcessor`) 及分片断点持久化 (`CheckpointManager`)。
- **渲染前后端对齐补强**：在后端光栅化模块补齐 `hidden` 图层跳过、文本左右居中对齐、`invert` 反白胶囊、`dashed` 虚线、圆形 (`circle`) 与 Code39 支持，与前端 4x Retina Canvas 渲染器保持一致。
- **非必要组件移除**：
  - 不迁入独立 FastAPI 服务入口、独立启动脚本及端口抢占管理模块；
  - 不迁入旧版原生 HTML/CSS/JS 前端，改为 Vue 3 + TypeScript 原生组件与工坊页签；
  - 严格剔除外部打印机驱动安装包及本地预编译 DLL 二进制文件，杜绝大体积二进制污染版本库。

## 2. 后端模块化架构 (`src/backend/services/biobank/label_print/`)
- `config.py`：相对路径管理运行态缓存目录 (`data/label_print/{templates,checkpoints}`)，与 `.gitignore` 对齐。
- `dll_loader.py`：在 Python 3.12+/3.13 移除标准库 `distutils` 的背景下，通过 `importlib.util.find_spec` 安全探测并注入轻量 `LooseVersion` 垫片以修复 `pylibdmtx` 运行时加载，同时按需挂载 Windows DLL 搜索路径。
- `printer_service.py`：放弃强绑定 `pywin32`，采用纯标准库 `ctypes` 显式声明 64 位安全 `argtypes`/`restype` 调用 Windows `winspool.drv` 下发 RAW ZPL 字节流；非 Windows 或无物理打印机时自动降级为仿真虚拟打印机。
- `templates.py`：以 `cryovial_2ml_dm`（30x15mm，圆角外框 + 中文种名 + 学名 + 编号 + 日期 + 盒位 + 代数 + 管序 + 57x57 DataMatrix）为默认内置首选，同时内置 `phage_cryovial_2ml_dm`、`cryovial_tube`、`cryovial_combo`（贝迪 THT-163-499 连体套装）、`asset_qr`、`serial_sn`，严格正则拦截自定义模板路径穿越。
- `biobank_adapter.py`：实现 `ZebraLabelPrinterAdapter` 协议接入，完成 `biobank.label_print.v1` 保藏载荷与 `records` 台账行的统一映射，支持按一株三管孔位 (`tube_slots`) 自动展开为 3 张独立管标签。
- `service.py` & `src/backend/routes/biobank_label_print.py`：提供 `/api/biobank/label-print/*` 薄路由接口；当携带 `preservation_batch_id` 打印成功时自动调用 `PreservationService.mark_batch_printed()` 回写批次及明细的 `print_status='printed'`，并广播 `data_updated` 事件。

## 3. 前端工程与全链路入库打通
- **渲染与数据引擎** (`src/web-next/src/views/Strain/modules/labelPrint/engine/`)：纯 TypeScript 重构 `mediaSpecs.ts`、`barcodeEncoder.ts`、`canvasRenderer.ts` 与 `recordMapper.ts`。
- **全局快捷打印确认弹窗** (`LabelPrintQuickModal.vue`)：支持一株三管展开切换、耗材/模板/打印机切换、双列/镜像/仅单列及逐个/逐份重复调度、4x 高清双列分页预览与实时 XY 偏移/浓度/速度校准。
- **菌毒种库全链路入口**：
  1. **批量保藏成功结果区与历史保藏批次**：可直接一键打印标签并实时刷新批次打印状态；
  2. **快速入库 / 孔位入库弹窗** (`SampleEntryDialog.vue`)：新增「入库后立即打印标签」勾选开关；
  3. **菌毒种台账工具栏** (`StrainListToolbar.vue` / `StrainListContainer.vue`)：支持多选样本批量打印；
  4. **样本详情弹窗** (`SampleDetailDialog.vue`)：支持单样本一键补打；
  5. **菌毒种管理第 7 工作台卡片** (`/strain/label-print` -> `LabelPrintModule.vue`)：集成可视化标签画布设计器（拖拽/方向键 1-dot 与 5-dot 微调/图层管理/变量池/自定义模板保存）与 4 类数据来源面板。

## 4. 样本代数 (`passage`) 与保存支序 (`tube_order`) 字段解耦与布局优化
- **语义分离与不伪造原则**：
  - 将模板右上角 `{passage}` 的语义与默认演示值统一还给样本代数（标签名 `代数`，默认示例 `P1`，右对齐 `x=227`）；在 `biobank_adapter.py` 与 `recordMapper.ts` 中新增对称的代数规范化函数（如 `1 -> P1`、`p2 -> P2`、`0` 或缺失置为空串不伪造）。
  - 新增独立字段 `{tube_order}`（标签名 `管序`，示例 `1/3`、`2/3`、`3/3`，未展开多管如 `3支`），并在 `build_label_print_payload` 补充透传真实代数字段 `passage`。
- **DM 码正上方紧凑胶囊布局**：
  - 在 `cryovial_2ml_dm` 与 `phage_cryovial_2ml_dm` 主模板中将 `{tube_order}` 挪至 DataMatrix 二维码正上方空白区域，采用黑底白字圆角胶囊（`x=223, y=35, size=11, align="right", invert=True`），并与右上角 `{passage}` 及下方 DM 码右边缘三点一线对齐；同时将两套 30x15mm 模板整体左移 5 dots（外框 `x=7, w=226`，左右边距各 7 dots 对称居中），避免整体偏右及与左侧文本碰撞。
  - 前端 `canvasRenderer.ts` 对齐后端 `rasterizer.py`：在插值结果为空时跳过空文本及空反白胶囊绘制；并在 `LabelDataSourcePanel.vue` 与 `LabelPrintQuickModal.vue` 将明细列表拆分为独立的「代数」与「管序」两列。
