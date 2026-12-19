<script setup lang="ts">
/**
 * StrainView - 菌毒种与配型资产工作台入口
 * 采用 8 卡片枢纽架构整合：保藏拓扑、台账入库、菌株-噬菌体配型谱、
 * 在线文档插件、在库统计看板、实验室属码与保藏规则及标签打印，并统一挂载全局详情与批量保藏工作台。
 */
import { computed, defineAsyncComponent, defineComponent, h, onActivated, onMounted, ref, watch } from 'vue'
import type { Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AsyncModuleError from '../components/common/AsyncModuleError.vue'
import AsyncModuleLoading from '../components/common/AsyncModuleLoading.vue'
import WorkbenchHubCard from '../components/layout/WorkbenchHubCard.vue'
import WorkbenchHubLayout from '../components/layout/WorkbenchHubLayout.vue'
import SampleDetailDialog from '../components/strain/SampleDetailDialog.vue'
import LysisLinkDialog from '../components/strain/LysisLinkDialog.vue'
import LabelPrintQuickModal from '../components/strain/LabelPrintQuickModal.vue'
import PreservationWorkbenchModal from './Strain/modules/catalog/components/PreservationWorkbenchModal.vue'
import { useI18n } from '../locales'
import { useAppStore } from '../stores/app'
import {
  useStrainStore,
  type PendingBlastDraft,
  type PreservationDraftItem,
} from '../stores/strain'
import { useWorkflowBusStore } from '../stores/workflowBus'
import { createLogger } from '../utils/logger'

const log = createLogger('StrainView')

const asyncOpts = {
  loadingComponent: AsyncModuleLoading,
  errorComponent: AsyncModuleError,
  delay: 150,
}

type ModuleLoader = () => Promise<{ default?: Component } & Record<string, unknown>>
const strainModuleLoaders = import.meta.glob('./Strain/modules/*/*.vue') as Record<string, ModuleLoader>

function defineStrainModule(modulePath: string, moduleName: string) {
  return defineAsyncComponent({
    ...asyncOpts,
    loader: async () => {
      const loader = strainModuleLoaders[modulePath]
      if (loader) {
        const mod = await loader()
        if (mod && mod.default) {
          return mod.default
        }
        return mod as unknown as Component
      }
      return defineComponent({
        name: moduleName,
        render() {
          return h('div', { class: 'workspace-placeholder' }, `${moduleName} 模块未就绪`)
        },
      })
    },
  })
}

const StorageModule = defineStrainModule('./Strain/modules/storage/StorageModule.vue', 'StorageModule')
const CatalogModule = defineStrainModule('./Strain/modules/catalog/CatalogModule.vue', 'CatalogModule')
const MatchingModule = defineStrainModule('./Strain/modules/matching/MatchingModule.vue', 'MatchingModule')
const ConnectorsModule = defineStrainModule('./Strain/modules/connectors/ConnectorsModule.vue', 'ConnectorsModule')
const AnalyticsModule = defineStrainModule('./Strain/modules/analytics/AnalyticsModule.vue', 'AnalyticsModule')
const TaxonomyModule = defineStrainModule('./Strain/modules/taxonomy/TaxonomyModule.vue', 'TaxonomyModule')
const LabelPrintModule = defineStrainModule('./Strain/modules/labelPrint/LabelPrintModule.vue', 'LabelPrintModule')

type StrainToolId =
  | 'storage'
  | 'catalog'
  | 'phage_catalog'
  | 'matching'
  | 'connectors'
  | 'analytics'
  | 'taxonomy'
  | 'label_print'

interface StrainToolItem {
  id: StrainToolId
  title: string
  description: string
  status: 'ready' | 'beta' | 'coming_soon'
}

const STRAIN_TOOL_ROUTES: Record<StrainToolId, string> = {
  storage: '/strain/storage',
  catalog: '/strain/catalog',
  phage_catalog: '/strain/phage-catalog',
  matching: '/strain/matching',
  connectors: '/strain/connectors',
  analytics: '/strain/analytics',
  taxonomy: '/strain/taxonomy',
  label_print: '/strain/label-print',
}

const { t } = useI18n()
const strain = useStrainStore()
const appStore = useAppStore()
const workflowBus = useWorkflowBusStore()

const route = useRoute() as ReturnType<typeof useRoute> | undefined
const router = useRouter() as ReturnType<typeof useRouter> | undefined

const tools = computed<StrainToolItem[]>(() => [
  {
    id: 'storage',
    title: t('strain.tool.storage.title'),
    description: t('strain.tool.storage.desc'),
    status: 'ready',
  },
  {
    id: 'catalog',
    title: t('strain.tool.catalog.title'),
    description: t('strain.tool.catalog.desc'),
    status: 'ready',
  },
  {
    id: 'phage_catalog',
    title: t('strain.tool.phage_catalog.title'),
    description: t('strain.tool.phage_catalog.desc'),
    status: 'ready',
  },
  {
    id: 'matching',
    title: t('strain.tool.matching.title'),
    description: t('strain.tool.matching.desc'),
    status: 'ready',
  },
  {
    id: 'connectors',
    title: t('strain.tool.connectors.title'),
    description: t('strain.tool.connectors.desc'),
    status: 'ready',
  },
  {
    id: 'analytics',
    title: t('strain.tool.analytics.title'),
    description: t('strain.tool.analytics.desc'),
    status: 'ready',
  },
  {
    id: 'taxonomy',
    title: t('strain.tool.taxonomy.title'),
    description: t('strain.tool.taxonomy.desc'),
    status: 'ready',
  },
  {
    id: 'label_print',
    title: t('strain.tool.label_print.title'),
    description: t('strain.tool.label_print.desc'),
    status: 'ready',
  },
])

const activeTool = ref<StrainToolId | null>(null)
const showSampleDetail = ref(false)

const selectedSample = computed(() => strain.activeRecord)
const currentToolTitle = computed(
  () => tools.value.find((item) => item.id === activeTool.value)?.title ?? ''
)
const showHeaderQuickEntry = computed(
  () => !activeTool.value || activeTool.value === 'storage',
)
const defaultEntrySampleType = computed<'Bacteria' | 'Phage'>(() =>
  activeTool.value === 'phage_catalog' ? 'Phage' : 'Bacteria',
)

function isValidToolId(raw: unknown): raw is StrainToolId {
  return typeof raw === 'string' && Object.prototype.hasOwnProperty.call(STRAIN_TOOL_ROUTES, raw)
}

function resolveToolFromRoute(): StrainToolId | null {
  const metaTool = route?.meta?.hubTool
  if (isValidToolId(metaTool)) return metaTool
  const rawQuery = route?.query?.tool
  const queryTool = Array.isArray(rawQuery) ? rawQuery[0] : rawQuery
  if (isValidToolId(queryTool)) return queryTool
  return null
}

function navigateToolRoute(toolId: StrainToolId | null): void {
  if (!router || typeof router.push !== 'function') return
  const targetPath = toolId ? STRAIN_TOOL_ROUTES[toolId] : '/strain'
  if (route?.path === targetPath && !(toolId === null && route?.query?.tool)) return
  void Promise.resolve(router.push(targetPath)).catch(() => {
    // 路由导航中止或无路由实例时保持本地状态可用
  })
}

function switchToTool(toolId: StrainToolId): void {
  activeTool.value = toolId
  navigateToolRoute(toolId)
}

function selectTool(tool: StrainToolItem): void {
  if (tool.status === 'coming_soon') return
  switchToTool(tool.id)
}

function handleBackToHub(): void {
  activeTool.value = null
  navigateToolRoute(null)
}

function closeSampleDetail(): void {
  showSampleDetail.value = false
  strain.setActiveRecord(null)
}

function handleSampleDeleted(): void {
  closeSampleDetail()
  strain.refreshFreezerOccupancy(false)
}

function convertBlastDraftToPreservation(draft: PendingBlastDraft): PreservationDraftItem {
  const meta = (draft.metadata && typeof draft.metadata === 'object' ? draft.metadata : {}) as Record<string, unknown>
  const rawSampleType = String(meta.sampleType ?? meta.sample_type ?? '').trim().toLowerCase()
  const speciesText = String(draft.species || '').trim()
  const isPhage = rawSampleType === 'phage' || /phage|噬菌体/i.test(speciesText)
  const sampleType: 'Bacteria' | 'Phage' = isPhage ? 'Phage' : 'Bacteria'
  const origCode = String(draft.strain || meta.original_code || meta.originalCode || '').trim()
  const speciesLatin = speciesText
  const accession = String(draft.accession || meta.accession || '').trim()
  const country = String(meta.country || '').trim()
  const source = String(meta.source || '').trim()
  const host = String(meta.host || '').trim()

  return {
    source_module: 'blast',
    sample_type: sampleType,
    original_code: origCode || undefined,
    phage_original_code: isPhage && origCode ? origCode : undefined,
    species: speciesText || undefined,
    species_latin: speciesLatin || undefined,
    accession: accession || undefined,
    country: country || undefined,
    source: source || undefined,
    host: host || undefined,
    sequence: typeof draft.sequence === 'string' && draft.sequence.trim() ? draft.sequence.trim() : undefined,
    identity: typeof meta.identity === 'number' || typeof meta.identity === 'string' ? meta.identity : undefined,
    evalue: typeof meta.evalue === 'string' && meta.evalue.trim() ? meta.evalue.trim() : undefined,
    passage: typeof meta.passage === 'string' && meta.passage.trim() ? meta.passage.trim() : undefined,
  }
}

function forwardBlastDraftToPreservation(): void {
  const draft = strain.consumePendingBlastDraft()
  if (!draft) return
  const item = convertBlastDraftToPreservation(draft)
  strain.enqueuePreservationDrafts([item])
  strain.openPreservationWorkbench({ sampleType: item.sample_type })
  appStore.showNotification('已将 BLAST 比对草稿加入批量保藏工作台，请补全必填项后编号入库', 'info')
}

async function consumeWorkflowAndDrafts(): Promise<void> {
  const artifact = workflowBus.consume('strain')
  if (artifact) {
    if (artifact.kind === 'host_matrix') {
      switchToTool('matching')
    } else {
      const targetSampleType = typeof artifact.metadata?.sampleType === 'string' ? artifact.metadata.sampleType : ''
      switchToTool(targetSampleType.toLowerCase() === 'phage' ? 'phage_catalog' : 'catalog')
      if (artifact.sampleId) {
        if (strain.records.length === 0 && !strain.isInitialized && typeof strain.initFromDatabase === 'function') {
          await strain.initFromDatabase(true)
        }
        const matched = strain.records.find((r) => r.id === artifact.sampleId)
        if (matched) {
          strain.setActiveRecord(matched)
        } else {
          appStore.showNotification(`已跳转台账，未匹配到样本 ${artifact.sampleId}`, 'info')
        }
      } else if (artifact.sequenceText) {
        strain.switchInputMode('text')
        strain.importText = artifact.sequenceText
        appStore.showNotification(`已接收「${artifact.label}」，请在快捷导入区核对入库`, 'info')
      } else if (artifact.label) {
        appStore.showNotification(`已接收数据：${artifact.label}`, 'info')
      }
    }
  }

  if (strain.pendingBlastDraft) {
    forwardBlastDraftToPreservation()
  }
}

watch(
  [() => route?.path, () => route?.meta?.hubTool, () => route?.query?.tool],
  () => {
    if (!route) return
    activeTool.value = resolveToolFromRoute()
  },
  { immediate: true }
)

watch(
  () => strain.activeRecord,
  (newVal) => {
    showSampleDetail.value = Boolean(newVal)
  },
  { immediate: true }
)

watch(
  () => strain.records.length,
  () => {
    if (activeTool.value === 'storage') {
      log.debug('[StrainView] 记录数变化，刷新物理拓扑占用状态')
      strain.refreshFreezerOccupancy(false)
    }
  }
)

watch(activeTool, (newTool) => {
  if (newTool === 'storage') {
    strain.refreshFreezerOccupancy(false)
  }
})

watch(
  () => workflowBus.pendingByTarget.strain,
  (pending) => {
    if (pending) {
      void consumeWorkflowAndDrafts()
    }
  }
)

watch(
  () => strain.pendingBlastDraft,
  (draft) => {
    if (draft) {
      forwardBlastDraftToPreservation()
    }
  },
  { immediate: true }
)

onMounted(() => {
  void consumeWorkflowAndDrafts()
})

onActivated(() => {
  void consumeWorkflowAndDrafts()
})
</script>

<template>
  <div class="strain-hub-shell">
    <WorkbenchHubLayout
      :title="t('strain.hub.title')"
      :subtitle="t('strain.hub.subtitle')"
      :active="Boolean(activeTool)"
      :active-title="currentToolTitle"
      :stat-label="t('strain.hub.stat_label')"
      :stat-value="tools.length"
      :back-label="t('strain.hub.back_label')"
      accent="blue"
      grid-min-width="310px"
      @back="handleBackToHub"
    >
      <template #header-extra>
        <button
          v-if="showHeaderQuickEntry"
          type="button"
          class="toolbar-btn action-btn"
          data-testid="open-preservation-workbench-btn"
          @click="strain.openPreservationWorkbench({ sampleType: defaultEntrySampleType })"
        >
          批量保藏工作台{{ strain.preservationQueue.length > 0 ? ` (${strain.preservationQueue.length})` : '' }}
        </button>
      </template>

      <template #grid>
        <WorkbenchHubCard
          v-for="tool in tools"
          :key="tool.id"
          :title="tool.title"
          :description="tool.description"
          :status="tool.status"
          :badge="tool.id === 'storage' && strain.pendingUnplacedBoxCount > 0 ? `待放 ${strain.pendingUnplacedBoxCount} 盒` : ''"
          accent="blue"
          :data-testid="`strain-hub-card-${tool.id}`"
          @select="selectTool(tool)"
        >
          <template #icon>
            <!-- 纯矢量 SVG 图标：严禁 Emoji -->
            <svg
              v-if="tool.id === 'storage'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#2563eb"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <rect x="4" y="2" width="16" height="20" rx="2" />
              <line x1="4" y1="10" x2="20" y2="10" />
              <line x1="8" y1="6" x2="8" y2="6.01" />
              <line x1="8" y1="14" x2="8" y2="17" />
              <rect x="11" y="13" width="6" height="5" rx="1" />
            </svg>

            <svg
              v-else-if="tool.id === 'catalog'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#059669"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <ellipse cx="12" cy="5" rx="8" ry="3" />
              <path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5" />
              <path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />
            </svg>

            <svg
              v-else-if="tool.id === 'phage_catalog'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#7c3aed"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polygon points="12 2 17 5 17 10 12 13 7 10 7 5 12 2" />
              <line x1="12" y1="13" x2="12" y2="18" />
              <path d="M12 18l-5 4M12 18l5 4M12 18v4" />
            </svg>

            <svg
              v-else-if="tool.id === 'matching'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#4f46e5"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="3" width="18" height="18" rx="2" />
              <line x1="3" y1="9" x2="21" y2="9" />
              <line x1="3" y1="15" x2="21" y2="15" />
              <line x1="9" y1="3" x2="9" y2="21" />
              <line x1="15" y1="3" x2="15" y2="21" />
              <circle cx="12" cy="12" r="1.4" fill="#4f46e5" />
              <circle cx="18" cy="18" r="1.4" fill="#4f46e5" />
            </svg>

            <svg
              v-else-if="tool.id === 'connectors'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#0284c7"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
              <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
            </svg>

            <svg
              v-else-if="tool.id === 'analytics'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#7c3aed"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <line x1="18" y1="20" x2="18" y2="10" />
              <line x1="12" y1="20" x2="12" y2="4" />
              <line x1="6" y1="20" x2="6" y2="14" />
              <line x1="3" y1="20" x2="21" y2="20" />
            </svg>

            <svg
              v-else-if="tool.id === 'taxonomy'"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#d97706"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M6 3v12" />
              <circle cx="18" cy="6" r="3" />
              <circle cx="6" cy="18" r="3" />
              <path d="M18 9a9 9 0 0 1-9 9" />
            </svg>

            <svg
              v-else
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="#0f766e"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polyline points="6 9 6 2 18 2 18 9" />
              <path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
              <rect x="6" y="14" width="12" height="8" />
            </svg>
          </template>
        </WorkbenchHubCard>
      </template>

      <template #workspace>
        <StorageModule v-if="activeTool === 'storage'" />
        <CatalogModule
          v-else-if="activeTool === 'catalog' || activeTool === 'phage_catalog'"
          :initial-mode="activeTool === 'phage_catalog' ? 'phage' : 'bacteria'"
        />
        <MatchingModule v-else-if="activeTool === 'matching'" />
        <ConnectorsModule v-else-if="activeTool === 'connectors'" />
        <AnalyticsModule
          v-else-if="activeTool === 'analytics'"
          @open-matching="switchToTool('matching')"
        />
        <TaxonomyModule v-else-if="activeTool === 'taxonomy'" />
        <LabelPrintModule v-else-if="activeTool === 'label_print'" />
      </template>
    </WorkbenchHubLayout>

    <!-- 批量保藏工作台（内置算号、盒子排布、预留打印载荷与远端写回） -->
    <PreservationWorkbenchModal
      :open="strain.preservationWorkbenchOpen"
      @close="strain.closePreservationWorkbench()"
    />

    <!-- 全局唯一样本详情对话框 -->
    <SampleDetailDialog
      v-if="showSampleDetail && selectedSample"
      :key="selectedSample.id"
      :record="selectedSample"
      @close="closeSampleDetail"
      @deleted="handleSampleDeleted"
    />

    <!-- 全局快捷标签打印确认弹窗 -->
    <LabelPrintQuickModal />

    <!-- 噬菌体 ⇄ 菌株裂解关联登记弹窗（全局唯一实例） -->
    <LysisLinkDialog />
  </div>
</template>

<style scoped>
.strain-hub-shell {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.toolbar-btn {
  padding: 6px 14px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 0.82rem;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  transition: background-color 0.16s, border-color 0.16s, color 0.16s;
}

.action-btn {
  color: #2563eb;
  border-color: #dbeafe;
  background: #eff6ff;
}

.action-btn:hover {
  background: #dbeafe;
  border-color: #2563eb;
}
</style>
