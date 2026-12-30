<script setup lang="ts">
/**
 * WorkbenchQueueCard - 全站 5 大异步分析工作台统一排队等待卡片
 * 统一承载排队动效、挂起状态徽章、当前队列位次、前序执行预览、可选等待列表、
 * 任务详情键值对网格及取消/挂起/恢复/新建操作栏。
 */
import { computed } from 'vue'
import BioStatusBadge from '../ui/BioStatusBadge.vue'

export interface QueueRunningTaskSummary {
  id: string
  name: string
}

export interface QueueWaitingItemSummary {
  id: string
  name: string
  position?: number
}

export interface QueueDetailField {
  label: string
  value: string
  mono?: boolean
  fullWidth?: boolean
}

const props = withDefaults(
  defineProps<{
    title: string
    pausedTitle?: string
    taskName: string
    subtitle?: string
    description?: string
    position?: number
    isPaused?: boolean
    accent?: 'amber' | 'blue'
    runningTask?: QueueRunningTaskSummary | null
    canViewRunning?: boolean
    waitingTasks?: QueueWaitingItemSummary[]
    currentTaskId?: string
    details?: QueueDetailField[]
    cancelLabel?: string
    pauseLabel?: string
    resumeLabel?: string
    newTaskLabel?: string
  }>(),
  {
    pausedTitle: '',
    subtitle: '',
    description: '前序任务完成后将自动开始本任务（按顺序逐个运行）。',
    position: 1,
    isPaused: false,
    accent: 'amber',
    runningTask: null,
    canViewRunning: false,
    waitingTasks: () => [],
    currentTaskId: '',
    details: () => [],
    cancelLabel: '取消排队',
    pauseLabel: '挂起排队队列',
    resumeLabel: '恢复队列派发',
    newTaskLabel: '继续提交新任务',
  }
)

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'pause'): void
  (e: 'resume'): void
  (e: 'new-task'): void
  (e: 'view-task', taskId: string): void
}>()

const headingText = computed(() =>
  props.isPaused ? props.pausedTitle || `${props.title}（已挂起）` : props.title
)

const accentStroke = computed(() => (props.accent === 'blue' ? '#2563eb' : '#d97706'))
</script>

<template>
  <div class="wb-queue-wrap">
    <div class="wb-queue-card" :class="`accent-${accent}`">
      <div class="wb-queue-anim" aria-hidden="true">
        <div v-if="!isPaused" class="wb-pulse-ring"></div>
        <div class="wb-queue-icon-circle">
          <svg width="30" height="30" viewBox="0 0 24 24" fill="none" :stroke="accentStroke" stroke-width="2">
            <circle cx="12" cy="12" r="10" />
            <polyline points="12 6 12 12 16 14" />
          </svg>
        </div>
      </div>

      <div class="wb-queue-status-row">
        <BioStatusBadge
          :status="isPaused ? 'paused' : 'queued'"
          :label="isPaused ? '队列已挂起（暂停派发）' : `排队位次 #${position || 1}`"
          size="md"
        />
        <BioStatusBadge
          v-if="isPaused && position"
          status="queued"
          :label="`位次 #${position}`"
          size="md"
        />
      </div>

      <h3 class="wb-queue-title">{{ headingText }}</h3>
      <p class="wb-queue-task">
        {{ subtitle || '当前任务' }}: <strong class="wb-queue-task-name">{{ taskName }}</strong>
      </p>
      <p v-if="description" class="wb-queue-desc">{{ description }}</p>

      <div v-if="runningTask" class="wb-queue-running-box">
        <div class="wb-qr-info">
          <BioStatusBadge status="running" label="正在执行" size="xs" />
          <span class="wb-qr-name" :title="runningTask.name">{{ runningTask.name }}</span>
        </div>
        <button
          v-if="canViewRunning"
          type="button"
          data-testid="wb-queue-view-running"
          class="wb-qr-link"
          @click="emit('view-task', runningTask.id)"
        >
          查看进度
        </button>
      </div>

      <div v-if="details.length > 0" class="wb-queue-details">
        <div
          v-for="(item, idx) in details"
          :key="`${item.label}-${idx}`"
          class="wb-qd-item"
          :class="{ 'is-full': item.fullWidth }"
        >
          <span class="wb-qd-label">{{ item.label }}</span>
          <span class="wb-qd-val" :class="{ 'is-mono': item.mono }" :title="item.value">{{ item.value }}</span>
        </div>
      </div>

      <div v-if="waitingTasks.length > 1" class="wb-queue-waiting">
        <div class="wb-qw-head">待运行排队序列 ({{ waitingTasks.length }})</div>
        <div
          v-for="(w, idx) in waitingTasks.slice(0, 6)"
          :key="w.id"
          class="wb-qw-row"
          :class="{ 'is-self': currentTaskId && w.id === currentTaskId }"
        >
          <span class="wb-qw-pos">#{{ w.position || idx + 1 }}</span>
          <span class="wb-qw-name">{{ w.name }}</span>
          <span v-if="currentTaskId && w.id === currentTaskId" class="wb-qw-self">当前查看</span>
        </div>
        <div v-if="waitingTasks.length > 6" class="wb-qw-more">
          其余 {{ waitingTasks.length - 6 }} 项可在左侧历史栏随时切换查看
        </div>
      </div>

      <slot name="extra" />

      <div class="wb-queue-actions">
        <button
          type="button"
          data-testid="wb-queue-cancel"
          class="wb-qbtn danger"
          @click="emit('cancel')"
        >
          {{ cancelLabel }}
        </button>
        <button
          type="button"
          data-testid="wb-queue-pause-toggle"
          class="wb-qbtn"
          :class="{ primary: isPaused }"
          @click="isPaused ? emit('resume') : emit('pause')"
        >
          {{ isPaused ? resumeLabel : pauseLabel }}
        </button>
        <button
          type="button"
          data-testid="wb-queue-new"
          class="wb-qbtn"
          @click="emit('new-task')"
        >
          {{ newTaskLabel }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.wb-queue-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 24px 16px;
  box-sizing: border-box;
}
.wb-queue-card {
  width: 100%;
  max-width: 580px;
  background: var(--bg-card);
  border: 1px solid var(--tone-warning-border);
  border-radius: var(--radius-xl);
  padding: 28px 24px;
  text-align: center;
  box-shadow: var(--shadow-md);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  box-sizing: border-box;
}
.wb-queue-card.accent-blue {
  border-color: var(--accent-blue-border);
}
.wb-queue-anim {
  position: relative;
  width: 68px;
  height: 68px;
  display: flex;
  align-items: center;
  justify-content: center;
}
.wb-queue-icon-circle {
  width: 58px;
  height: 58px;
  border-radius: 50%;
  background: var(--status-queued-bg);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--z-base);
}
.wb-queue-card.accent-blue .wb-queue-icon-circle {
  background: var(--accent-blue-soft);
}
.wb-pulse-ring {
  position: absolute;
  inset: 0;
  border-radius: 50%;
  border: 2px solid var(--tone-warning-accent);
  animation: bio-ring-pulse 2s ease-out infinite;
}
.wb-queue-card.accent-blue .wb-pulse-ring {
  border-color: var(--bio-blue-500);
}
.wb-queue-status-row {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wb-queue-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text-strong);
}
.wb-queue-task {
  margin: 0;
  font-size: 13px;
  color: var(--text-secondary);
  max-width: 100%;
  word-break: break-word;
}
.wb-queue-task-name {
  color: var(--text-strong);
}
.wb-queue-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-muted);
  line-height: 1.55;
  max-width: 480px;
}
.wb-queue-running-box {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  border-radius: var(--radius-md);
  background: var(--accent-blue-soft);
  border: 1px solid var(--accent-blue-border);
  text-align: left;
  box-sizing: border-box;
}
.wb-qr-info {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}
.wb-qr-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-qr-link {
  border: 1px solid var(--bio-blue-300);
  background: var(--bg-card);
  color: var(--accent-blue);
  font-size: 11.5px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
}
.wb-qr-link:hover {
  background: var(--status-running-bg);
}
.wb-queue-details {
  width: 100%;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  text-align: left;
  box-sizing: border-box;
}
.wb-qd-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.wb-qd-item.is-full {
  grid-column: 1 / -1;
}
.wb-qd-label {
  font-size: 11px;
  color: var(--text-muted);
}
.wb-qd-val {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-qd-val.is-mono {
  font-family: var(--font-mono);
  font-size: 11.5px;
}
.wb-queue-waiting {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  text-align: left;
  box-sizing: border-box;
}
.wb-qw-head {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-secondary);
  margin-bottom: 2px;
}
.wb-qw-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 6px;
  border-radius: var(--radius-xs);
  font-size: 12px;
  color: var(--text-primary);
}
.wb-qw-row.is-self {
  background: var(--accent-blue-soft);
  color: var(--accent-blue-hover);
  font-weight: 600;
}
.wb-qw-pos {
  font-weight: 700;
  color: var(--bio-amber-600);
  flex-shrink: 0;
}
.wb-qw-name {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-qw-self {
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  background: var(--status-running-bg);
  color: var(--status-running-fg);
  flex-shrink: 0;
}
.wb-qw-more {
  font-size: 11px;
  color: var(--text-subtle);
  margin-top: 2px;
}
.wb-queue-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
}
.wb-qbtn {
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  color: var(--text-primary);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--bio-transition-fast), border-color var(--bio-transition-fast), color var(--bio-transition-fast);
}
.wb-qbtn:hover {
  background: var(--bg-surface);
  border-color: var(--text-subtle);
}
.wb-qbtn.primary {
  border-color: var(--accent-blue);
  background: var(--accent-blue);
  color: var(--bio-white);
  box-shadow: var(--shadow-primary-btn);
}
.wb-qbtn.primary:hover {
  background: var(--accent-blue-hover);
}
.wb-qbtn.danger {
  border-color: var(--tone-error-border);
  background: var(--tone-error-bg);
  color: var(--bio-red-600);
}
.wb-qbtn.danger:hover {
  background: var(--bio-red-100);
  border-color: var(--bio-red-300);
}
</style>
