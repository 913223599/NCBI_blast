# 3D 冰箱渲染分级开关与低配机挪盒越用越卡根因修复记录

本文档记录对 3D 超低温冰箱数字孪生舞台（`freezer3d`）进行的低配设备渲染性能分级改造、设置页开关集成，以及 3D 挪盒操作渐进式卡顿根因排查与修复详情。

## 1. 挪盒操作越用越卡的 4 项实锤根因与修复

1. **逐帧误删重建空槽位贴纸（60fps Canvas/GPU 绞肉机）**
   - **根因**：`buildEmptyBayLabelOnRig` 将空槽引导贴纸资源（`256×160` Canvas 纹理、平面网格与材质）推入了物理盒标托管列表 `overviewLabelDisposables`。每当抽屉拉出时，`stepAnimations` 对空闲盒位检查 `overviewLabelDisposables.length > 0`，误判为需回收物理盒标并调用 `releaseBoxOverviewLabels` 将空位标当场销毁；紧接着下一帧抽屉标签维护又重新创建该空槽贴纸，导致在低配核显上形成每帧反复生成并销毁 Canvas 纹理的恶性循环。
   - **修复**：在 [geometryBuilders.ts](../../../src/web-next/src/components/strain/freezer3d/geometryBuilders.ts) 拆出独立的 `emptyBayLabelDisposables` 队列，在 [boxDetailBuilder.ts](../../../src/web-next/src/components/strain/freezer3d/boxDetailBuilder.ts) 拆出 `releasePhysicalBoxLabels` 与 `releaseEmptyBayLabel`，[Freezer3DSceneController.ts](../../../src/web-next/src/components/strain/freezer3d/Freezer3DSceneController.ts) 在闲置回收及腾空槽位仅释放物理盒标，杜绝空槽贴纸被反复重建。

2. **大尺寸盒标纹理多重托管引发的永久累积泄漏**
   - **根因**：`ensureBoxOverviewLabelBuilt` 此前在将 `labelMesh` / `overviewLabelMesh` 资源（`1024×384` 与 `1024×640` Canvas 纹理）推入 `overviewLabelDisposables` 的同时，还将其重复加入 `rack.detailBag`；但挪盒腾空或切换释放盒标时仅 `dispose()` 了前者而未清理 `rack.detailBag`，造成频繁预放/撤回操作下架内未收回时大纹理持续驻留与重复堆积。
   - **修复**：`ensureBoxOverviewLabelBuilt` 统一采用 `boxRig.overviewLabelDisposables` 单一所有权托管（由抽屉释放、架回收及盒标清理链路闭环调用），彻底切断对 `rack.detailBag` 的冗余强引用。

3. **`setFreezers` 重建时销毁重绘跨冰箱共享资产**
   - **根因**：每次挪盒提交后数据库重载触发场景重建时，`Freezer3DSceneController.setFreezers` 会整袋 `disposeBag(this.freezerBag)` 销毁全局 `sharedAssets`（含两套 256×256 拉丝/烤漆噪点贴图与 25+ PBR 着色器材质），随后重新 CPU 绘制噪点图并触发全套着色器重编译，且提交后同时存在多路冗余同步刷新。
   - **修复**：将 `this.sharedAssets` 挂载至生命周期常驻的 `this.staticBag`，重建冰箱阵列仅清理 `this.freezerBag`；同时移除 `useFreezer3DRelocate` 中重复的 `refreshFreezerOccupancy(false)` 调用，并在 [Freezer3DStage.vue](../../../src/web-next/src/components/strain/freezer3d/Freezer3DStage.vue) 增加微任务合批 `scheduleSyncSceneData()`。

4. **挪盒空槽检查全表扫描与深度监听开销**
   - **修复**：[useFreezer3DRelocate.ts](../../../src/web-next/src/components/strain/freezer3d/useFreezer3DRelocate.ts) 引入 `occupiedRecordBoxKeySet` 索引实现 `O(1)` 空槽核验；[Freezer3DStage.vue](../../../src/web-next/src/components/strain/freezer3d/Freezer3DStage.vue) 新增 `occupiedBoxIdSet` 并移除 `watch(relocateOverlay)` 上的 `{ deep: true }`。

## 2. 3D 冰箱渲染性能分级与设置页开关

- **新增档位策略模块（[renderProfile.ts](../../../src/web-next/src/components/strain/freezer3d/renderProfile.ts)）**：
  - 自动探测 WebGL 2、各向异性上限、GPU 渲染器名（识别软件渲染 `SwiftShader/llvmpipe/WARP` 及入门级核显）及 CPU 核心数；
  - 支持三档配置：`auto`（自动识别推荐）、`quality`（高清画质）、`performance`（流畅模式）。
- **流畅模式全链路降载措施**：
  - 锁定 `1x DPR`、关闭 MSAA、跳过 `RoomEnvironment` PMREM 环境反射及微表面凹凸/拉丝贴图；
  - 切换 `MeshLambertMaterial` 轻量着色器（通过 `createSurfaceMaterial` 统一封装），各向异性采样限制 `<= 2`；
  - [textureFactory.ts](../../../src/web-next/src/components/strain/freezer3d/textureFactory.ts) 对动态文字/标签 Canvas 启用 `textureScale = 0.5` 等比绘制（显存直降 75%），并新增静态底座接触阴影贴图（`createContactShadowTexture`）替代实时 `PCFSoftShadowMap` Pass；
  - 选中冻存管后静止状态下的脉冲高亮环渲染在流畅模式限流至 `24fps`。
- **全局状态与设置页开关**：
  - 在 [app.ts](../../../src/web-next/src/stores/app.ts) 新增持久化状态 `freezer3dRenderMode`（`localStorage` 键名 `freezer3d_render_mode`）；
  - 在设置页 [UserInterfacePanel.vue](../../../src/web-next/src/components/settings/UserInterfacePanel.vue)「界面显示与语言」新增「3D 冰箱渲染性能」切换卡片及硬件推荐探测摘要；切换后切回 3D 冰箱舞台时自动无缝重建视图。

## 3. 定向验证覆盖

- [freezer3d.test.ts](../../../src/web-next/src/components/strain/freezer3d/__tests__/freezer3d.test.ts) 新增用例 31~34：覆盖空盒位贴纸防重绘、挪盒重复预放/撤回零纹理泄漏、低配 GPU 判定与设置页切换持久化、半分辨率贴图与静态阴影平面生成及 `setFreezers` 复用常驻 `sharedAssets`。

## 4. 左侧保藏栏收起与样本列表真分页按需渲染

- **左侧栏收起/展开（[StrainSidebar.vue](../../../src/web-next/src/components/strain/StrainSidebar.vue) + [StorageModule.vue](../../../src/web-next/src/views/Strain/modules/storage/StorageModule.vue)）**：
  - 在保藏管理侧栏头部增加「收起」按钮，收起后释放左侧 `320px` 空间使右侧 3D/2D 舞台通过 `ResizeObserver` 自动扩展，并在主工具栏最左侧展示「展开侧栏」入口；收起状态持久化至 `localStorage`（`storage_sidebar_collapsed`）。
- **样本列表真分页按需加载**：
  - 移除 `allGroupedEntries` 原有的 300 条硬截断上限，改为全量分组后按每页 `20 / 50 / 100` 条切片渲染（默认 20 条）；仅对当前页可见样本切片计算物理定位路径 `getLocationPath` 与挂载 DOM，搜索防抖与切换每页条数时自动复位回第 1 页并重置滚动条。
  - 在 `zh_CN/workbench.json` 与 `en_US/workbench.json` 对称新增 `strain.sidebar.{collapse,expand,page_prev,page_next,page_summary,page_size_label}` 词典键；新增测试文件 [strainSidebarPagination.test.ts](../../../src/web-next/src/components/strain/__tests__/strainSidebarPagination.test.ts) 完成覆盖。
