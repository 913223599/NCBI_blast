<script setup lang="ts">
/**
 * BatchLinkTasksModal - 生信分析任务批量关联向导
 * 可从菌株/噬菌体台账、配型谱干湿基因组联动栏及侵染预测状态条打开：
 * 1. 自动识别任务名匹配库内标准编号/原编号的待关联项，勾选一键批量确认；
 * 2. 列出全部已完成注释/噬菌体结构/前噬菌体/组装任务，按任务名智能推荐样本，快速配对或解除关联。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { getBridge } from '../../bridge'
import type {
  GenomicLinkCandidate,
  LinkableGenomicTask,
} from '../../bridge/domains/biobankMatching'
import { useAppStore } from '../../stores/app'
import { useStrainStore, type StrainRecord } from '../../stores/strain'
import SearchableSampleSelect from '../common/SearchableSampleSelect.vue'
import type { SampleOption } from '../common/SearchableSampleSelect.vue'
import {
  formatAnalysisModuleLabel,
  resolveRecordOriginalCode,
  scoreSampleMatchForTask,
} from '../../utils/analysisLinkLabels'
import { createLogger } from '../../utils/logger'

const logger = createLogger('BatchLinkTasksModal')

interface Props {
  open: boolean
  defaultModule?: string
}

const props = withDefaults(defineProps<Props>(), {
  defaultModule: 'all',
})

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'linked'): void
}>()

const appStore = useAppStore()
const strainStore = useStrainStore()

const loading = ref<boolean>(false)
const applyingBatch = ref<boolean>(false)
const bindingTaskKey = ref<string>('')
const syncingFeatures = ref<boolean>(false)

const autoCandidates = ref<GenomicLinkCandidate[]>([])
const selectedAutoKeys = ref<string[]>([])
const tasks = ref<LinkableGenomicTask[]>([])
const moduleFilter = ref<string>('all')
const linkStateFilter = ref<'unlinked' | 'all'>('unlinked')
const searchQuery = ref<string>('')

// 每条任务对应的待绑定样本选择草稿
const draftSampleByTask = ref<Record<string, string>>({})

function candKey(c: GenomicLinkCandidate): string {
  return `${c.sample_id}::${c.module}::${c.task_id}`
}

function tKey(t: LinkableGenomicTask): string {
  return `${t.module}::${t.task_id}`
}

const baseSampleRecords = computed<StrainRecord[]>(() => {
  return [...(strainStore.records || [])].filter(
    (r) => r.sampleType === 'Phage' || r.sampleType === 'Bacteria'
  )
})

function buildSampleOptionsForTask(task: LinkableGenomicTask): SampleOption[] {
  const linkedSet = new Set(task.linked_sample_ids || [])
  const scored = baseSampleRecords.value
    .filter((r) => !linkedSet.has(r.id))
    .map((rec) => {
      const orig = resolveRecordOriginalCode(rec)
      const score = scoreSampleMatchForTask(rec, task.task_name)
      return { rec, orig, score }
    })

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score
    const wantPhage = task.module === 'phage_structure' || (task.sample_type || '').toUpperCase() === 'PHAGE'
    const aMatch = wantPhage ? a.rec.sampleType === 'Phage' : a.rec.sampleType === 'Bacteria'
    const bMatch = wantPhage ? b.rec.sampleType === 'Phage' : b.rec.sampleType === 'Bacteria'
    if (aMatch !== bMatch) return aMatch ? -1 : 1
    return (a.rec.sampleCode || a.rec.name).localeCompare(b.rec.sampleCode || b.rec.name)
  })

  return scored.map(({ rec, orig, score }) => ({
    id: rec.id,
    name: `${rec.sampleCode || rec.name}${orig ? ` (${orig})` : ''}`,
    type: rec.sampleType === 'Phage' ? 'PHAGE' : 'BACTERIA',
    countLabel: score >= 70 ? '推荐匹配' : undefined,
    subtitle: rec.species || undefined,
  }))
}

const filteredTasks = computed<LinkableGenomicTask[]>(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return tasks.value.filter((t) => {
    if (moduleFilter.value !== 'all' && t.module !== moduleFilter.value) return false
    if (linkStateFilter.value === 'unlinked' && t.linked_sample_ids.length > 0) return false
    if (q) {
      const linkedText = (t.linked_samples || [])
        .map((s) => `${s.sample_code} ${s.name} ${s.original_code || ''}`)
        .join(' ')
      const hay = `${t.task_name} ${t.task_id} ${formatAnalysisModuleLabel(t.module)} ${linkedText}`.toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })
})

const unlinkedCount = computed(() => tasks.value.filter((t) => t.linked_sample_ids.length === 0).length)

async function loadData(): Promise<void> {
  loading.value = true
  try {
    if (!strainStore.isInitialized || strainStore.records.length === 0) {
      await strainStore.initFromDatabase?.(true)
    }
    const bridge = getBridge()
    const [scanRes, taskRes] = await Promise.all([
      typeof bridge.getGenomicLinkCandidates === 'function'
        ? bridge.getGenomicLinkCandidates()
        : Promise.resolve({ candidates: [], total_candidates: 0, existing_links: 0 }),
      typeof bridge.listLinkableAnalysisTasks === 'function'
        ? bridge.listLinkableAnalysisTasks({ limit: 300 })
        : Promise.resolve({ items: [], total: 0 }),
    ])
    autoCandidates.value = scanRes?.candidates ?? []
    selectedAutoKeys.value = autoCandidates.value.map(candKey)
    tasks.value = taskRes?.items ?? []
  } catch (err) {
    logger.error('加载可关联生信分析任务失败:', err)
    appStore.showNotification('加载可关联任务列表失败', 'error')
  } finally {
    loading.value = false
  }
}

function toggleAutoCandidate(key: string): void {
  selectedAutoKeys.value = selectedAutoKeys.value.includes(key)
    ? selectedAutoKeys.value.filter((k) => k !== key)
    : [...selectedAutoKeys.value, key]
}

async function applyAutoCandidates(): Promise<void> {
  const picked = autoCandidates.value.filter((c) => selectedAutoKeys.value.includes(candKey(c)))
  if (picked.length === 0) return
  applyingBatch.value = true
  try {
    const res = await getBridge().applyGenomicLinkCandidates(picked)
    if (res && res.success !== false) {
      appStore.showNotification(`已批量关联 ${res.linked_count ?? picked.length} 条分析任务`, 'success')
      emit('linked')
      await loadData()
    } else {
      appStore.showNotification(res?.error || '批量写入关联失败', 'error')
    }
  } catch (err) {
    logger.error('批量写入任务关联异常:', err)
    appStore.showNotification('批量写入关联失败', 'error')
  } finally {
    applyingBatch.value = false
  }
}

async function bindSingleTask(task: LinkableGenomicTask): Promise<void> {
  const key = tKey(task)
  const sid = draftSampleByTask.value[key]
  if (!sid) return
  bindingTaskKey.value = key
  try {
    const bridge = getBridge()
    const res = await bridge.saveAnalysisLink({
      sample_id: sid,
      module: task.module,
      task_id: task.task_id,
      task_name: task.task_name,
      status: 'completed',
      summary: task.summary || {},
    })
    if (res && res.success !== false) {
      const nextDraft = { ...draftSampleByTask.value }
      delete nextDraft[key]
      draftSampleByTask.value = nextDraft
      appStore.showNotification(`已绑定任务 ${task.task_name}`, 'success')
      emit('linked')
      await loadData()
    } else {
      appStore.showNotification(res?.error || '绑定任务失败', 'error')
    }
  } catch (err) {
    logger.error('绑定分析任务异常:', err)
    appStore.showNotification('绑定分析任务失败', 'error')
  } finally {
    bindingTaskKey.value = ''
  }
}

async function handleSyncFeatures(): Promise<void> {
  syncingFeatures.value = true
  try {
    const res = await getBridge().syncGenomicFeatures({ force_refresh: false, prefer_blast: true })
    if (res && res.success !== false) {
      appStore.showNotification(
        `特征同步完成：尾丝噬菌体 ${res.phages_with_rbp} 株 · 防御宿主 ${res.hosts_with_defense} 株 · 比对缓存 ${res.homology_pairs_cached} 对`,
        'success'
      )
      emit('linked')
    } else {
      appStore.showNotification(res?.error || '同步特征失败', 'error')
    }
  } catch (err) {
    logger.error('同步尾丝与防御特征失败:', err)
    appStore.showNotification('同步特征失败', 'error')
  } finally {
    syncingFeatures.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      moduleFilter.value = props.defaultModule || 'all'
      void loadData()
    }
  }
)

onMounted(() => {
  if (props.open) {
    moduleFilter.value = props.defaultModule || 'all'
    void loadData()
  }
})
</script>

<template>
  <div v-if="open" class="wb-dialog-overlay" data-testid="batch-link-tasks-modal" @click.self="emit('close')">
    <div class="wb-dialog-content batch-link-card">
      <div class="wb-dialog-header">
        <div>
          <h3 class="modal-title">关联生信分析任务</h3>
          <p class="modal-sub">
            将已完成的全基因组注释、噬菌体结构、前噬菌体扫描或组装任务关联到菌毒种库样本；绑定注释/结构后自动刷新尾丝与防御特征。
          </p>
        </div>
        <button type="button" class="close-x-btn" aria-label="关闭" @click="emit('close')">&times;</button>
      </div>

      <div class="wb-dialog-body batch-body">
        <!-- 1. 自动匹配推荐区 -->
        <section v-if="autoCandidates.length > 0" class="auto-box" data-testid="batch-auto-candidates">
          <div class="auto-head">
            <span><strong>自动匹配到 {{ autoCandidates.length }} 条待关联任务</strong>（按标准编号 / 原始编号匹配）</span>
            <button
              type="button"
              class="wb-btn-primary compact-btn"
              :disabled="applyingBatch || selectedAutoKeys.length === 0"
              data-testid="batch-apply-auto-btn"
              @click="applyAutoCandidates"
            >
              {{ applyingBatch ? '写入中...' : `批量确认关联 (${selectedAutoKeys.length})` }}
            </button>
          </div>
          <div class="auto-list">
            <label v-for="cand in autoCandidates" :key="candKey(cand)" class="auto-item">
              <input
                type="checkbox"
                :checked="selectedAutoKeys.includes(candKey(cand))"
                @change="toggleAutoCandidate(candKey(cand))"
              />
              <span class="mod-pill">{{ formatAnalysisModuleLabel(cand.module) }}</span>
              <span class="task-txt">{{ cand.task_name }}</span>
              <span class="arrow-txt">→</span>
              <strong>{{ cand.sample_code }}</strong>
              <span class="tok-txt">匹配 {{ cand.matched_token }}</span>
            </label>
          </div>
        </section>

        <!-- 2. 全量任务筛选与逐条快配 -->
        <div class="filter-bar">
          <div class="filter-tabs">
            <button
              type="button"
              class="ft-btn"
              :class="{ active: linkStateFilter === 'unlinked' }"
              @click="linkStateFilter = 'unlinked'"
            >
              未关联 ({{ unlinkedCount }})
            </button>
            <button
              type="button"
              class="ft-btn"
              :class="{ active: linkStateFilter === 'all' }"
              @click="linkStateFilter = 'all'"
            >
              全部任务 ({{ tasks.length }})
            </button>
          </div>

          <select v-model="moduleFilter" class="wb-select select-mod">
            <option value="all">全部模块</option>
            <option value="annotation">全基因组注释</option>
            <option value="phage_structure">噬菌体结构</option>
            <option value="phage_discovery">前噬菌体扫描</option>
            <option value="assembly">基因组组装</option>
          </select>

          <input
            v-model="searchQuery"
            type="text"
            class="wb-input search-inp"
            placeholder="搜索任务名 / 样本编号..."
          />
        </div>

        <div v-if="loading" class="empty-state">正在读取已完成的生信分析任务...</div>
        <div v-else-if="filteredTasks.length === 0" class="empty-state">
          {{ linkStateFilter === 'unlinked' ? '所有已完成生信任务均已关联样本' : '暂无符合条件的已完成生信任务' }}
        </div>
        <div v-else class="task-rows">
          <div v-for="task in filteredTasks" :key="tKey(task)" class="task-row" data-testid="batch-task-row">
            <div class="task-info">
              <div class="task-title-line">
                <span class="mod-pill">{{ formatAnalysisModuleLabel(task.module) }}</span>
                <strong class="task-name" :title="task.task_name">{{ task.task_name }}</strong>
              </div>
              <div v-if="task.linked_samples && task.linked_samples.length > 0" class="linked-chips">
                <span
                  v-for="s in task.linked_samples"
                  :key="s.sample_id"
                  class="linked-chip"
                >
                  已关联: {{ s.sample_code }}{{ s.original_code ? ` (${s.original_code})` : '' }}
                </span>
              </div>
            </div>

            <div class="task-bind-controls">
              <div class="sample-picker-wrap">
                <SearchableSampleSelect
                  v-model="draftSampleByTask[tKey(task)]"
                  :options="buildSampleOptionsForTask(task)"
                  :show-import-option="false"
                  placeholder="搜索并选择归属样本..."
                  search-placeholder="搜标准编号 / 原编号 / 物种..."
                  count-unit="株可选"
                />
              </div>
              <button
                type="button"
                class="wb-btn-outline compact-btn"
                :disabled="!draftSampleByTask[tKey(task)] || bindingTaskKey === tKey(task)"
                data-testid="batch-row-bind-btn"
                @click="bindSingleTask(task)"
              >
                {{ bindingTaskKey === tKey(task) ? '绑定中...' : '绑定' }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <div class="wb-dialog-footer batch-footer">
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="syncingFeatures"
          data-testid="batch-sync-features-btn"
          @click="handleSyncFeatures"
        >
          {{ syncingFeatures ? '正在刷新特征与同源缓存...' : '同步全部尾丝与防御比对缓存' }}
        </button>
        <button type="button" class="wb-btn-primary" @click="emit('close')">完成</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.batch-link-card {
  width: min(900px, 94vw);
  max-height: 86vh;
  display: flex;
  flex-direction: column;
}

.modal-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
}

.modal-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: #64748b;
}

.close-x-btn {
  border: none;
  background: transparent;
  font-size: 22px;
  line-height: 1;
  color: #64748b;
  cursor: pointer;
  padding: 2px 6px;
}

.batch-body {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.auto-box {
  padding: 10px 12px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.auto-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 12.5px;
  color: #1e3a8a;
}

.auto-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 140px;
  overflow-y: auto;
}

.auto-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #1e293b;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.filter-tabs {
  display: inline-flex;
  background: #f1f5f9;
  border-radius: 7px;
  padding: 2px;
  gap: 2px;
}

.ft-btn {
  border: none;
  background: transparent;
  color: #475569;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 5px;
  cursor: pointer;
}

.ft-btn.active {
  background: #ffffff;
  color: #2563eb;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.select-mod {
  min-width: 130px;
  height: 32px;
  font-size: 12px;
}

.search-inp {
  flex: 1;
  min-width: 180px;
  height: 32px;
  font-size: 12px;
}

.task-rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.task-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
}

.task-info {
  flex: 1;
  min-width: 240px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.task-title-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.mod-pill {
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 6px;
  border-radius: 4px;
  background: #e0f2fe;
  color: #0369a1;
  flex-shrink: 0;
}

.task-name {
  font-size: 13px;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.linked-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.linked-chip {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #a7f3d0;
}

.task-bind-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 340px;
  max-width: 100%;
}

.sample-picker-wrap {
  flex: 1;
  min-width: 0;
}

.arrow-txt {
  color: #64748b;
  font-weight: 700;
}

.tok-txt {
  font-size: 11px;
  color: #2563eb;
}

.compact-btn {
  padding: 5px 12px;
  font-size: 12px;
  flex-shrink: 0;
}

.empty-state {
  text-align: center;
  padding: 28px 12px;
  color: #94a3b8;
  font-size: 13px;
}

.batch-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
</style>
