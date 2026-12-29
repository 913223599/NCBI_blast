/**
 * NCBI Bio-Station 前端内部基础组件库总索引 (BioUI)
 * 分层结构：
 * 1. components/ui/        基础原语层（BioDialog / BioStatusBadge / BioEmptyState / BioMetricStrip / BioTabs）
 * 2. components/workbench/ 工作台模式层（AnalysisWorkbenchShell / WorkbenchQueueCard / WorkbenchProgressCard / WorkbenchHistoryList / WorkbenchHistoryCard）
 * 3. components/common/    全站通用交互件（SearchableSampleSelect / SendToMenu / AppConfirmDialog / UniversalUpload 等）
 * 4. components/bio/       生信领域公共件（UnifiedBioInput / ContigSelector / BatchDirectoryPicker / TaskSampleLinkBadge）
 */
export * from './ui'
export * from './workbench'
export { default as SearchableSampleSelect } from './common/SearchableSampleSelect.vue'
export type {
  SampleCategoryTab,
  SampleOption,
  SampleOptionStat,
  SampleOptionTag,
} from './common/SearchableSampleSelect.vue'
export { default as SendToMenu } from './common/SendToMenu.vue'
export { default as UniversalUpload } from './common/UniversalUpload.vue'
export { default as BatchDirectoryPicker } from './bio/BatchDirectoryPicker.vue'
export { default as ContigSelector } from './bio/ContigSelector.vue'
export { default as TaskSampleLinkBadge } from './bio/TaskSampleLinkBadge.vue'
export { default as UnifiedBioInput } from './bio/UnifiedBioInput.vue'
