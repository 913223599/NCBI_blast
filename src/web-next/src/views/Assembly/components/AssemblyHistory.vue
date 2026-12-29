<script setup lang="ts">
/**
 * AssemblyHistory - 基因组拼接历史任务与队列卡片列表
 */
import { computed, ref } from 'vue';
import { useI18n } from '../../../locales';
import type { AssemblyTaskItem } from '../types';

const { t } = useI18n();

const props = defineProps<{
  tasks: AssemblyTaskItem[];
  activeId: string;
  isLoading: boolean;
}>();

const emit = defineEmits<{
  (e: 'select', item: AssemblyTaskItem): void;
  (e: 'delete', taskId: string): void;
  (e: 'refresh'): void;
  (e: 'compare-synteny', items: AssemblyTaskItem[]): void;
}>();

const batchCompareMode = ref(false);
const selectedCompareIds = ref<string[]>([]);

const completedCount = computed(
  () => props.tasks.filter((tItem) => tItem.status === 'completed').length
);

const selectedCompareTasks = computed(() => {
  const set = new Set(selectedCompareIds.value);
  return props.tasks.filter((tItem) => tItem.status === 'completed' && set.has(tItem.id));
});

function toggleBatchMode(): void {
  batchCompareMode.value = !batchCompareMode.value;
  if (!batchCompareMode.value) {
    selectedCompareIds.value = [];
  }
}

function toggleCompareSelection(item: AssemblyTaskItem): void {
  if (item.status !== 'completed') return;
  const idx = selectedCompareIds.value.indexOf(item.id);
  if (idx >= 0) {
    selectedCompareIds.value.splice(idx, 1);
  } else if (selectedCompareIds.value.length < 20) {
    selectedCompareIds.value.push(item.id);
  }
}

function handleCardClick(item: AssemblyTaskItem): void {
  if (batchCompareMode.value) {
    toggleCompareSelection(item);
    return;
  }
  emit('select', item);
}

function launchBatchSynteny(): void {
  if (selectedCompareTasks.value.length < 2) return;
  emit('compare-synteny', selectedCompareTasks.value);
  batchCompareMode.value = false;
  selectedCompareIds.value = [];
}

function formatTime(timestamp: number): string {
  if (!timestamp) return '-';
  const d = new Date(timestamp * 1000);
  const now = new Date();
  const isToday = d.toDateString() === now.toDateString();
  const timeStr = d.toTimeString().slice(0, 8);
  if (isToday) return timeStr;
  return `${d.getMonth() + 1}-${d.getDate()} ${timeStr.slice(0, 5)}`;
}

function getStatusBadgeClass(status: string) {
  switch (status) {
    case 'completed': return 'badge-completed';
    case 'running': return 'badge-running';
    case 'queued':
    case 'pending': return 'badge-queued';
    case 'failed':
    case 'error': return 'badge-failed';
    case 'aborted': return 'badge-aborted';
    default: return 'badge-default';
  }
}

function getStatusText(status: string) {
  switch (status) {
    case 'completed': return t('assembly.history.status.completed');
    case 'running': return t('assembly.history.status.running');
    case 'queued':
    case 'pending': return t('assembly.history.status.queued');
    case 'failed':
    case 'error': return t('assembly.history.status.failed');
    case 'aborted': return t('assembly.history.status.aborted');
    default: return status || t('assembly.history.status.waiting');
  }
}
function getTaskEngineLabel(item: AssemblyTaskItem): string {
  const eng = String(
    item.results?.engine ||
    item.config?.params?.engine ||
    item.config?.engine ||
    ''
  ).toLowerCase();
  return eng.includes('spades') ? 'SPAdes' : '';
}
</script>

<template>
  <div class="assembly-history-container">
    <div class="history-header">
      <span class="total-count">{{ t('assembly.history.count', { count: tasks.length }) }}</span>
      <div class="header-right-tools">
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
        <button type="button" class="refresh-btn" :class="{ 'is-loading': isLoading }" @click="emit('refresh')" :title="t('assembly.history.refresh_title')">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M23 4v6h-6M1 20v-6h6" />
            <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
          </svg>
        </button>
      </div>
    </div>

    <div v-if="tasks.length === 0" class="history-empty">
      <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="#94a3b8" stroke-width="1.5">
        <rect x="2" y="3" width="20" height="18" rx="2" />
        <line x1="8" y1="12" x2="16" y2="12" />
      </svg>
      <p>{{ t('assembly.history.empty') }}</p>
    </div>

    <div v-else class="history-list scroll-v">
      <div 
        v-for="item in tasks" 
        :key="item.id" 
        class="history-card"
        :class="{
          'is-active': !batchCompareMode && item.id === activeId,
          'is-compare-selected': batchCompareMode && selectedCompareIds.includes(item.id),
          'is-compare-disabled': batchCompareMode && item.status !== 'completed',
        }"
        role="button"
        tabindex="0"
        @click="handleCardClick(item)"
        @keydown.enter.prevent="handleCardClick(item)"
        @keydown.space.prevent="handleCardClick(item)"
      >
        <div class="card-top">
          <input
            v-if="batchCompareMode"
            type="checkbox"
            class="compare-chk"
            :checked="selectedCompareIds.includes(item.id)"
            :disabled="item.status !== 'completed'"
            @click.stop
            @change="toggleCompareSelection(item)"
          />
          <span class="task-name" :title="item.name || item.id">{{ item.name || item.id }}</span>
          <span class="status-badge" :class="getStatusBadgeClass(item.status)">
            <span v-if="item.status === 'running'" class="pulse-dot"></span>
            {{ getStatusText(item.status) }}
          </span>
        </div>

        <div class="card-tags">
          <span v-if="getTaskEngineLabel(item)" class="engine-tag">{{ getTaskEngineLabel(item) }}</span>
          <span class="tech-tag">{{ item.tech || 'NGS' }}</span>
          <span v-if="item.sample_type" class="type-tag">{{ item.sample_type }}</span>
          <span class="time-text">{{ formatTime(item.created_at) }}</span>
        </div>

        <div v-if="item.results && (item.results.contigs !== undefined || item.results.total_length)" class="card-stats">
          <span class="stat-pill">Contigs: <b>{{ item.results.contigs || 0 }}</b></span>
          <span class="stat-pill">N50: <b>{{ item.results.n50 ? (item.results.n50 / 1000).toFixed(1) : '0.0' }}k</b></span>
          <span class="stat-pill">GC: <b>{{ item.results.gc_percent !== undefined && item.results.gc_percent !== null ? item.results.gc_percent : '0' }}%</b></span>
        </div>

        <div class="card-actions" @click.stop>
          <button type="button" class="delete-btn" @click="emit('delete', item.id)" :title="t('assembly.history.delete_title')">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <polyline points="3 6 5 6 21 6" />
              <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
            </svg>
          </button>
        </div>
      </div>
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
.history-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  border-bottom: 1px solid #f1f5f9;
}
.total-count {
  font-size: 0.75rem;
  color: #64748b;
  font-weight: 600;
}
.refresh-btn {
  background: transparent;
  border: none;
  cursor: pointer;
  color: #94a3b8;
  padding: 4px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all 0.2s;
}
.refresh-btn:hover {
  color: #2563eb;
  background: #f1f5f9;
}
.refresh-btn.is-loading svg {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

.history-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.history-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  height: 200px;
  color: #94a3b8;
  font-size: 0.8rem;
  gap: 8px;
}

.history-card {
  position: relative;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  cursor: pointer;
  transition: all 0.2s;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.history-card:hover {
  border-color: #cbd5e1;
  box-shadow: 0 2px 6px rgba(0,0,0,0.03);
}
.history-card.is-active {
  border-color: #3b82f6;
  background: #f8faff;
  box-shadow: 0 0 0 1px #3b82f6;
}
/* 仅对非首折历史任务卡片启用离屏延迟渲染，配对 contain-intrinsic-size 防止滚动跳动 */
.history-card:nth-child(n + 14) {
  content-visibility: auto;
  contain-intrinsic-size: auto none auto 86px;
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.task-name {
  font-size: 0.85rem;
  font-weight: 600;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}

.status-badge {
  font-size: 0.7rem;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.badge-completed { background: #dcfce7; color: #15803d; }
.badge-running { background: #dbeafe; color: #1d4ed8; }
.badge-queued { background: #fef9c3; color: #a16207; }
.badge-failed { background: #fee2e2; color: #b91c1c; }
.badge-aborted { background: #f1f5f9; color: #64748b; }
.badge-default { background: #f8fafc; color: #64748b; }

.pulse-dot {
  width: 5px;
  height: 5px;
  background: #2563eb;
  border-radius: 50%;
  animation: pulse 1.5s infinite;
}
.engine-tag {
  font-size: 0.65rem;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  background: #ede9fe;
  color: #6d28d9;
}
@keyframes pulse {
  0% { transform: scale(0.9); opacity: 0.6; }
  50% { transform: scale(1.3); opacity: 1; }
  100% { transform: scale(0.9); opacity: 0.6; }
}

.card-tags {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.7rem;
}
.tech-tag {
  background: #f1f5f9;
  color: #475569;
  padding: 1px 5px;
  border-radius: 3px;
  font-weight: 600;
}
.type-tag {
  background: #eff6ff;
  color: #2563eb;
  padding: 1px 5px;
  border-radius: 3px;
  font-weight: 500;
}
.time-text {
  margin-left: auto;
  color: #94a3b8;
  font-size: 0.68rem;
}

.card-stats {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.7rem;
  color: #64748b;
  background: #f8fafc;
  padding: 4px 6px;
  border-radius: 4px;
}
.stat-pill b {
  color: #1e293b;
}

.card-actions {
  position: absolute;
  top: 8px;
  right: 8px;
  opacity: 0;
  transition: opacity 0.2s;
}
.history-card:hover .card-actions {
  opacity: 1;
}
.delete-btn {
  background: rgba(255,255,255,0.9);
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  padding: 3px 4px;
  color: #94a3b8;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.delete-btn:hover {
  color: #ef4444;
  border-color: #fca5a5;
  background: #fee2e2;
}
.header-right-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}
.compare-toggle-btn {
  border: 1px solid #cbd5e1;
  background: #fff;
  color: #334155;
  font-size: 0.7rem;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 5px;
  cursor: pointer;
}
.compare-toggle-btn.active {
  background: #2563eb;
  border-color: #2563eb;
  color: #fff;
}
.compare-chk {
  margin: 0;
  cursor: pointer;
}
.history-card.is-compare-selected {
  border-color: #2563eb;
  background: #eff6ff;
}
.history-card.is-compare-disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.batch-compare-footer {
  padding: 8px 10px;
  border-top: 1px solid #e2e8f0;
  background: #f8fafc;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.batch-count {
  font-size: 0.74rem;
  color: #475569;
  font-weight: 600;
}
.batch-launch-btn {
  border: none;
  background: #2563eb;
  color: #fff;
  font-size: 0.74rem;
  font-weight: 600;
  padding: 5px 10px;
  border-radius: 6px;
  cursor: pointer;
}
.batch-launch-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
