<script setup lang="ts">
/**
 * TaskSampleLinkBadge - 生信分析结果页顶部「关联菌毒种库样本」轻量胶囊组件
 * 嵌入全基因组注释、噬菌体结构、前噬菌体发现、基因组组装等结果页头部：
 * - 已关联：展示菌毒种库标准编号徽章，点击可跳转样本详情、追加关联或解除绑定；
 * - 未关联：一键展开可搜索样本浮层（自动按任务名与库内编号/原编号置顶推荐），选中即写入关联并同步尾丝/防御特征。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import { getBridge } from '../../bridge'
import { useAppStore } from '../../stores/app'
import { useStrainStore, type SampleAnalysisLink, type StrainRecord } from '../../stores/strain'
import { useWorkflowBusStore } from '../../stores/workflowBus'
import { BioEmptyState, BioTabs, type BioTabItem } from '../ui'
import {
  formatAnalysisModuleLabel,
  resolveRecordOriginalCode,
  scoreSampleMatchForTask,
} from '../../utils/analysisLinkLabels'
import { createLogger } from '../../utils/logger'

const logger = createLogger('TaskSampleLinkBadge')

interface Props {
  module: 'annotation' | 'phage_structure' | 'phage_discovery' | 'assembly' | 'phylo'
  taskId: string
  taskName?: string
  sampleTypeHint?: string
  resultPath?: string
  summary?: Record<string, unknown> | null
}

const props = withDefaults(defineProps<Props>(), {
  taskName: '',
  sampleTypeHint: '',
  resultPath: '',
  summary: null,
})

const emit = defineEmits<{
  (e: 'links-changed', links: SampleAnalysisLink[]): void
}>()

const hasPinia = Boolean(getActivePinia())
const appStore = hasPinia ? useAppStore() : null
const strainStore = hasPinia ? useStrainStore() : null
const workflowBus = hasPinia ? useWorkflowBusStore() : null

const containerRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)

const isOpen = ref<boolean>(false)
const loadingLinks = ref<boolean>(false)
const savingLink = ref<boolean>(false)
const linkedRows = ref<SampleAnalysisLink[]>([])
const searchQuery = ref<string>('')
const typeFilter = ref<'all' | 'Phage' | 'Bacteria'>('all')

const sampleTypeTabs: BioTabItem[] = [
  { value: 'all', label: '全部' },
  { value: 'Phage', label: '噬菌体' },
  { value: 'Bacteria', label: '细菌/宿主' },
]

function onSelectSampleType(val: string): void {
  if (val === 'all' || val === 'Phage' || val === 'Bacteria') {
    typeFilter.value = val
  }
}

const primaryLink = computed<SampleAnalysisLink | null>(() => linkedRows.value[0] || null)

function resolveLinkDisplayCode(link: SampleAnalysisLink): string {
  if (link.sample_code) return link.sample_code
  if (link.sample_name) return link.sample_name
  const rec = strainStore?.records.find((r) => r.id === link.sample_id)
  if (rec) return rec.sampleCode || rec.name || link.sample_id
  return link.sample_id
}

function resolveLinkOriginalCode(link: SampleAnalysisLink): string {
  if (link.original_code) return link.original_code
  const rec = strainStore?.records.find((r) => r.id === link.sample_id)
  return rec ? resolveRecordOriginalCode(rec) : ''
}

const linkedSampleIdSet = computed(() => new Set(linkedRows.value.map((r) => r.sample_id)))

const candidateSamples = computed<Array<{ record: StrainRecord; score: number; orig: string }>>(() => {
  const all = strainStore?.records ?? []
  const q = searchQuery.value.trim().toLowerCase()
  const out: Array<{ record: StrainRecord; score: number; orig: string }> = []

  for (const rec of all) {
    if (linkedSampleIdSet.value.has(rec.id)) continue
    if (typeFilter.value === 'Phage' && rec.sampleType !== 'Phage') continue
    if (typeFilter.value === 'Bacteria' && rec.sampleType !== 'Bacteria') continue
    const orig = resolveRecordOriginalCode(rec)
    if (q) {
      const hay = [rec.sampleCode, rec.name, orig, rec.species, rec.accession]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      if (!hay.includes(q)) continue
    }
    const score = scoreSampleMatchForTask(rec, props.taskName || props.taskId)
    out.push({ record: rec, score, orig })
  }

  out.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score
    if (props.sampleTypeHint) {
      const hintPhage = props.sampleTypeHint.toUpperCase() === 'PHAGE'
      const aMatch = hintPhage ? a.record.sampleType === 'Phage' : a.record.sampleType === 'Bacteria'
      const bMatch = hintPhage ? b.record.sampleType === 'Phage' : b.record.sampleType === 'Bacteria'
      if (aMatch !== bMatch) return aMatch ? -1 : 1
    }
    return (a.record.sampleCode || a.record.name).localeCompare(b.record.sampleCode || b.record.name)
  })

  return out.slice(0, 60)
})

async function loadCurrentLinks(): Promise<void> {
  const tid = (props.taskId || '').trim()
  if (!tid) {
    linkedRows.value = []
    emit('links-changed', [])
    return
  }
  const bridge = getBridge()
  if (typeof bridge.listAnalysisLinks !== 'function') {
    linkedRows.value = []
    return
  }
  loadingLinks.value = true
  try {
    const res = await bridge.listAnalysisLinks({
      module: props.module,
      task_id: tid,
    })
    const items = Array.isArray(res?.items) ? res.items : []
    linkedRows.value = items
    emit('links-changed', items)
  } catch (err) {
    logger.debug('查询当前分析任务关联样本失败:', err)
  } finally {
    loadingLinks.value = false
  }
}

async function ensureRecordsLoaded(): Promise<void> {
  if (!strainStore) return
  if (!strainStore.isInitialized || strainStore.records.length === 0) {
    try {
      await strainStore.initFromDatabase?.(true)
    } catch (err) {
      logger.warn('加载菌毒种库记录失败:', err)
    }
  }
}

async function togglePopover(): Promise<void> {
  isOpen.value = !isOpen.value
  if (isOpen.value) {
    const hint = (props.sampleTypeHint || '').toUpperCase()
    if (hint === 'PHAGE') typeFilter.value = 'Phage'
    else if (hint === 'BACTERIA') typeFilter.value = 'Bacteria'
    else typeFilter.value = 'all'
    void ensureRecordsLoaded()
    await nextTick()
    searchInputRef.value?.focus()
  }
}

async function bindSample(rec: StrainRecord): Promise<void> {
  if (savingLink.value || !props.taskId) return
  const bridge = getBridge()
  if (typeof bridge.saveAnalysisLink !== 'function') return
  savingLink.value = true
  try {
    const res = await bridge.saveAnalysisLink({
      sample_id: rec.id,
      module: props.module,
      task_id: props.taskId,
      task_name: props.taskName || props.taskId,
      status: 'completed',
      result_path: props.resultPath || '',
      summary: props.summary || {},
    })
    if (res && res.success !== false) {
      const code = rec.sampleCode || rec.name || rec.id
      appStore?.showNotification(`已关联至样本 ${code}`, 'success')
      searchQuery.value = ''
      await loadCurrentLinks()
    } else {
      appStore?.showNotification(res?.error || '关联样本失败', 'error')
    }
  } catch (err) {
    logger.error('绑定样本关联异常:', err)
    appStore?.showNotification('关联样本失败，请稍后重试', 'error')
  } finally {
    savingLink.value = false
  }
}

async function unbindLink(link: SampleAnalysisLink): Promise<void> {
  if (savingLink.value) return
  const bridge = getBridge()
  if (typeof bridge.deleteAnalysisLink !== 'function') return
  savingLink.value = true
  try {
    const res = await bridge.deleteAnalysisLink(link.id)
    if (res && res.success !== false) {
      appStore?.showNotification(`已解除与 ${resolveLinkDisplayCode(link)} 的关联`, 'success')
      await loadCurrentLinks()
    } else {
      appStore?.showNotification(res?.error || '解除关联失败', 'error')
    }
  } catch (err) {
    logger.error('解除样本关联异常:', err)
    appStore?.showNotification('解除关联失败，请稍后重试', 'error')
  } finally {
    savingLink.value = false
  }
}

function jumpToSampleDetail(link: SampleAnalysisLink): void {
  if (!workflowBus) return
  isOpen.value = false
  workflowBus.dispatchTo('strain', {
    kind: 'sample_ids',
    label: resolveLinkDisplayCode(link),
    sourceModule: props.module,
    sourceTaskId: props.taskId,
    sampleId: link.sample_id,
    sampleIds: [link.sample_id],
    metadata: {
      openDetail: true,
      detailTab: 'links',
      sampleType: link.sample_type || undefined,
    },
  })
}

function handleOutsideClick(event: MouseEvent): void {
  if (!isOpen.value) return
  const target = event.target as Node | null
  if (containerRef.value && target && !containerRef.value.contains(target)) {
    isOpen.value = false
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && isOpen.value) {
    isOpen.value = false
  }
}

watch(
  () => [props.module, props.taskId] as const,
  () => {
    isOpen.value = false
    void loadCurrentLinks()
  },
  { immediate: true }
)

onMounted(() => {
  document.addEventListener('click', handleOutsideClick)
  document.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  document.removeEventListener('click', handleOutsideClick)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div v-if="hasPinia && taskId" ref="containerRef" class="task-sample-link-wrap" data-testid="task-sample-link-badge">
    <button
      type="button"
      class="link-pill-trigger"
      :class="{ linked: linkedRows.length > 0, open: isOpen }"
      :title="
        primaryLink
          ? `已关联菌毒种库样本 ${resolveLinkDisplayCode(primaryLink)}（点击管理或跳转样本详情）`
          : `将当前${formatAnalysisModuleLabel(module)}任务关联到菌毒种库样本`
      "
      data-testid="task-sample-link-trigger"
      @click.stop="togglePopover"
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
        <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
        <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
      </svg>
      <template v-if="loadingLinks && linkedRows.length === 0">
        <span>检查关联...</span>
      </template>
      <template v-else-if="primaryLink">
        <span>
          样本: {{ resolveLinkDisplayCode(primaryLink) }}
          <template v-if="resolveLinkOriginalCode(primaryLink)">
            ({{ resolveLinkOriginalCode(primaryLink) }})
          </template>
        </span>
        <span v-if="linkedRows.length > 1" class="multi-badge">+{{ linkedRows.length - 1 }}</span>
      </template>
      <template v-else>
        <span>关联库内样本</span>
      </template>
    </button>

    <div v-if="isOpen" class="link-popover" data-testid="task-sample-link-popover" @click.stop>
      <div class="pop-header">
        <span class="pop-title">菌毒种库样本关联</span>
        <span class="pop-sub">{{ formatAnalysisModuleLabel(module) }}</span>
      </div>

      <!-- 已关联列表 -->
      <div v-if="linkedRows.length > 0" class="linked-section">
        <div class="sec-label">已关联样本 ({{ linkedRows.length }})</div>
        <div v-for="link in linkedRows" :key="link.id" class="linked-row" data-testid="task-linked-sample-row">
          <button
            type="button"
            class="sample-jump-btn"
            data-testid="task-linked-sample-jump"
            @click="jumpToSampleDetail(link)"
          >
            <strong>{{ resolveLinkDisplayCode(link) }}</strong>
            <span v-if="resolveLinkOriginalCode(link)" class="orig-txt">{{ resolveLinkOriginalCode(link) }}</span>
            <span v-if="link.species" class="species-txt">{{ link.species }}</span>
          </button>
          <button
            type="button"
            class="unbind-btn"
            :disabled="savingLink"
            data-testid="task-linked-sample-unbind"
            @click="unbindLink(link)"
          >
            解绑
          </button>
        </div>
      </div>

      <!-- 搜索并绑定新样本 -->
      <div class="bind-section">
        <div class="sec-label">{{ linkedRows.length > 0 ? '追加关联其他样本' : '搜索并绑定库内样本' }}</div>
        <div class="search-row">
          <input
            ref="searchInputRef"
            v-model="searchQuery"
            type="text"
            class="pop-search-input"
            placeholder="搜标准编号 / 原始编号 / 物种..."
            data-testid="task-sample-search-input"
          />
        </div>
        <div class="type-tabs">
          <BioTabs
            :model-value="typeFilter"
            :items="sampleTypeTabs"
            variant="pill"
            size="sm"
            aria-label="样本类别筛选"
            @update:model-value="onSelectSampleType"
          />
        </div>

        <div class="candidate-list">
          <BioEmptyState
            v-if="candidateSamples.length === 0"
            title="未找到匹配样本"
            description="可先在菌毒种库入库建档"
            :compact="true"
            icon="search"
          />
          <button
            v-for="item in candidateSamples"
            :key="item.record.id"
            type="button"
            class="candidate-item"
            :disabled="savingLink"
            :data-testid="`task-sample-option-${item.record.id}`"
            @click="bindSample(item.record)"
          >
            <div class="cand-main">
              <span class="cand-code">{{ item.record.sampleCode || item.record.name }}</span>
              <span v-if="item.orig" class="cand-orig">{{ item.orig }}</span>
              <span v-if="item.score >= 70" class="cand-rec">推荐</span>
            </div>
            <div class="cand-meta">
              <span>{{ item.record.sampleType === 'Phage' ? '噬菌体' : '细菌' }}</span>
              <span v-if="item.record.species">· {{ item.record.species }}</span>
            </div>
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.task-sample-link-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.link-pill-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px dashed var(--text-subtle);
  background: var(--bg-surface);
  color: var(--bio-slate-700);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}

.link-pill-trigger:hover,
.link-pill-trigger.open {
  border-color: var(--accent-blue);
  color: var(--accent-blue-hover);
  background: var(--accent-blue-soft);
}

.link-pill-trigger.linked {
  border-style: solid;
  border-color: var(--bio-green-300);
  background: var(--bio-emerald-50);
  color: var(--bio-emerald-700);
}

.link-pill-trigger.linked:hover {
  border-color: var(--bio-emerald-400);
  background: var(--bio-emerald-100);
}

.multi-badge {
  font-size: 10.5px;
  font-weight: 700;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--bio-emerald-600);
  color: var(--bio-white);
}

.link-popover {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: var(--z-modal);
  width: 320px;
  background: var(--bg-card);
  border: 1px solid var(--border-strong);
  border-radius: 10px;
  box-shadow: 0 12px 28px -6px rgba(15, 23, 42, 0.18);
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pop-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--border-light);
}

.pop-title {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text-strong);
}

.pop-sub {
  font-size: 11px;
  color: var(--text-muted);
}

.sec-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 5px;
}

.linked-section {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-bottom: 8px;
  border-bottom: 1px dashed var(--border-color);
}

.linked-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 5px 7px;
  border-radius: 6px;
  background: var(--bio-green-50);
  border: 1px solid var(--bio-green-200);
}

.sample-jump-btn {
  flex: 1;
  min-width: 0;
  border: none;
  background: transparent;
  padding: 0;
  text-align: left;
  cursor: pointer;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  color: var(--bio-emerald-800);
  font-size: 12px;
}

.sample-jump-btn:hover strong {
  text-decoration: underline;
}

.orig-txt {
  font-size: 11px;
  color: var(--bio-emerald-700);
  background: var(--bio-emerald-100);
  padding: 0 4px;
  border-radius: 3px;
}

.species-txt {
  font-size: 11px;
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.unbind-btn {
  border: none;
  background: transparent;
  color: var(--bio-red-600);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 5px;
  border-radius: 4px;
  flex-shrink: 0;
}

.unbind-btn:hover {
  background: var(--status-failed-bg);
}

.pop-search-input {
  width: 100%;
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  font-size: 12px;
  color: var(--text-strong);
  box-sizing: border-box;
  outline: none;
}

.pop-search-input:focus {
  border-color: var(--accent-blue);
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.14);
}

.type-tabs {
  display: flex;
  gap: 4px;
  margin-top: 6px;
}

.type-tab {
  border: none;
  background: var(--bg-subtle);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: 5px;
  cursor: pointer;
}

.type-tab.active {
  background: var(--accent-blue);
  color: var(--bio-white);
}

.candidate-list {
  margin-top: 6px;
  max-height: 210px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.candidate-item {
  width: 100%;
  text-align: left;
  border: 1px solid transparent;
  background: var(--bg-card);
  border-radius: 6px;
  padding: 6px 8px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.candidate-item:hover {
  background: var(--accent-blue-soft);
  border-color: var(--accent-blue-border);
}

.cand-main {
  display: flex;
  align-items: center;
  gap: 5px;
}

.cand-code {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-strong);
}

.cand-orig {
  font-size: 11px;
  color: var(--text-secondary);
  background: var(--bg-subtle);
  padding: 0 4px;
  border-radius: 3px;
}

.cand-rec {
  font-size: 10px;
  font-weight: 700;
  color: var(--accent-blue-hover);
  background: var(--status-running-bg);
  padding: 0 5px;
  border-radius: 999px;
}

.cand-meta {
  font-size: 11px;
  color: var(--text-muted);
  display: flex;
  gap: 4px;
}

.empty-tip {
  text-align: center;
  padding: 16px 8px;
  font-size: 12px;
  color: var(--text-subtle);
}
</style>
