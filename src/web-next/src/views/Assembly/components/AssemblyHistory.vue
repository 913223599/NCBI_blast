<script setup lang="ts">
/**
 * AssemblyHistory - 基因组拼接历史任务与队列卡片列表
 * 复用 WorkbenchHistoryList + WorkbenchHistoryCard，保留共线性批量多选能力。
 */
import { computed, ref } from 'vue'
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../components/workbench'
import { useI18n } from '../../../locales'
import type { AssemblyTaskItem } from '../types'

const { t } = useI18n()

const props = defineProps<{
  tasks: AssemblyTaskItem[]
  activeId: string
  isLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'select', item: AssemblyTaskItem): void
  (e: 'delete', taskId: string): void
  (e: 'refresh'): void
  (e: 'compare-synteny', items: AssemblyTaskItem[]): void
}>()

const batchCompareMode = ref(false)
const selectedCompareIds = ref<string[]>([])

const completedCount = computed(
  () => props.tasks.filter((tItem) => tItem.status === 'completed').length
)

const selectedCompareTasks = computed(() => {
  const set = new Set(selectedCompareIds.value)
  return props.tasks.filter((tItem) => tItem.status === 'completed' && set.has(tItem.id))
})

function toggleBatchMode(): void {
  batchCompareMode.value = !batchCompareMode.value
  if (!batchCompareMode.value) selectedCompareIds.value = []
}

function toggleCompareSelection(item: AssemblyTaskItem): void {
  if (item.status !== 'completed') return
  const idx = selectedCompareIds.value.indexOf(item.id)
  if (idx >= 0) {
    selectedCompareIds.value.splice(idx, 1)
  } else if (selectedCompareIds.value.length < 20) {
    selectedCompareIds.value.push(item.id)
  }
}

function handleCardClick(item: AssemblyTaskItem): void {
  if (batchCompareMode.value) {
    toggleCompareSelection(item)
    return
  }
  emit('select', item)
}

function launchBatchSynteny(): void {
  if (selectedCompareTasks.value.length < 2) return
  emit('compare-synteny', selectedCompareTasks.value)
  batchCompareMode.value = false
  selectedCompareIds.value = []
}

function formatTime(timestamp: number): string {
  if (!timestamp) return '-'
  const d = new Date(timestamp * 1000)
  const now = new Date()
  const timeStr = d.toTimeString().slice(0, 8)
  if (d.toDateString() === now.toDateString()) return timeStr
  return `${d.getMonth() + 1}-${d.getDate()} ${timeStr.slice(0, 5)}`
}

function getStatusText(status: string): string {
  switch (status) {
    case 'completed': return t('assembly.history.status.completed')
    case 'running': return t('assembly.history.status.running')
    case 'queued':
    case 'pending': return t('assembly.history.status.queued')
    case 'failed':
    case 'error': return t('assembly.history.status.failed')
    case 'aborted': return t('assembly.history.status.aborted')
    default: return status || t('assembly.history.status.waiting')
  }
}

function getTaskEngineLabel(item: AssemblyTaskItem): string {
  const eng = String(
    item.results?.engine || item.config?.params?.engine || item.config?.engine || ''
  ).toLowerCase()
  return eng.includes('spades') ? 'SPAdes' : ''
}
</script>

<template>
  <div class="assembly-history-container">
    <div class="assembly-history-body">
      <WorkbenchHistoryList
        :count="tasks.length"
        :count-label="t('assembly.history.count', { count: tasks.length })"
        :is-loading="isLoading"
        :empty-title="t('assembly.history.empty')"
        @refresh="emit('refresh')"
      >
        <template #toolbar-actions>
          <button
            v-if="completedCount >= 2"
            type="button"
            data-testid="assembly-batch-synteny-toggle"
            class="compare-toggle-btn"
            :class="{ active: batchCompareMode }"
            title="勾选多份已完成拼接任务发起共线性比较"
            @click="toggleBatchMode"
          >
            {{ batchCompareMode ? '退出多选' : '共线性多选' }}
          </button>
        </template>

        <WorkbenchHistoryCard
          v-for="item in tasks"
          :key="item.id"
          :title="item.name || item.id"
          :status="item.status"
          :status-label="getStatusText(item.status)"
          :active="!batchCompareMode && item.id === activeId"
          :selected="batchCompareMode && selectedCompareIds.includes(item.id)"
          :progress="item.progress"
          :time-text="formatTime(item.created_at)"
          :class="{ 'is-compare-disabled': batchCompareMode && item.status !== 'completed' }"
          @select="handleCardClick(item)"
        >
          <template v-if="batchCompareMode" #prefix>
            <input
              type="checkbox"
              class="compare-chk"
              :checked="selectedCompareIds.includes(item.id)"
              :disabled="item.status !== 'completed'"
              @click.stop
              @change="toggleCompareSelection(item)"
            />
          </template>

          <template #badges>
            <span v-if="getTaskEngineLabel(item)" class="engine-tag">{{ getTaskEngineLabel(item) }}</span>
            <span class="tech-tag">{{ item.tech || 'NGS' }}</span>
            <span v-if="item.sample_type" class="type-tag">{{ item.sample_type }}</span>
          </template>

          <template
            v-if="item.results && (item.results.contigs !== undefined || item.results.total_length)"
            #metrics
          >
            <span>Contigs: <b>{{ item.results.contigs || 0 }}</b></span>
            <span>N50: <b>{{ item.results.n50 ? (item.results.n50 / 1000).toFixed(1) : '0.0' }}k</b></span>
            <span>GC: <b>{{ item.results.gc_percent ?? '0' }}%</b></span>
          </template>

          <template #actions>
            <button
              type="button"
              class="asm-del-btn"
              :title="t('assembly.history.delete_title')"
              @click="emit('delete', item.id)"
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <polyline points="3 6 5 6 21 6" />
                <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
              </svg>
            </button>
          </template>
        </WorkbenchHistoryCard>
      </WorkbenchHistoryList>
    </div>

    <div v-if="batchCompareMode" class="batch-compare-footer">
      <span class="batch-count">已选 {{ selectedCompareTasks.length }} 份</span>
      <button
        type="button"
        data-testid="assembly-batch-synteny-launch"
        class="batch-launch-btn"
        :disabled="selectedCompareTasks.length < 2"
        @click="launchBatchSynteny"
      >
        发起共线性比较 ({{ selectedCompareTasks.length }})
      </button>
    </div>
  </div>
</template>

<style scoped>
.assembly-history-container {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.assembly-history-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px;
}
.compare-toggle-btn {
  height: 26px;
  padding: 0 8px;
  border-radius: 6px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.compare-toggle-btn.active {
  background: #0f766e;
  border-color: #0f766e;
  color: #ffffff;
}
.compare-chk {
  margin: 0;
  flex-shrink: 0;
}
.is-compare-disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.engine-tag,
.tech-tag,
.type-tag {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 5px;
  border-radius: 4px;
}
.engine-tag { background: #ede9fe; color: #6d28d9; }
.tech-tag { background: #f1f5f9; color: #475569; }
.type-tag { background: #eff6ff; color: #2563eb; }
.asm-del-btn {
  border: none;
  background: transparent;
  color: #94a3b8;
  width: 22px;
  height: 22px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.asm-del-btn:hover {
  background: #fee2e2;
  color: #dc2626;
}
.batch-compare-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
  flex-shrink: 0;
}
.batch-count {
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
}
.batch-launch-btn {
  height: 28px;
  padding: 0 10px;
  border: none;
  border-radius: 6px;
  background: #0f766e;
  color: #ffffff;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.batch-launch-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
