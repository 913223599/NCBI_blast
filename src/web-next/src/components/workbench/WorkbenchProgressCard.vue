<script setup lang="ts">
/**
 * WorkbenchProgressCard - 全站 5 大异步分析工作台统一运行进度与日志终端面板
 * 统一承载运行标题、百分比胶囊、操作按钮（中止 / 新建排队 / 查看结果）、
 * 渐变进度条、可选阶段步骤条以及自动滚底实时日志终端与一键复制。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useAppStore } from '../../stores/app'
import { copyTextToClipboard } from '../../utils/clipboard'
import BioStatusBadge from '../ui/BioStatusBadge.vue'

export interface ProgressPhaseStep {
  id: string | number
  name: string
  startAt: number
  doneAt: number
}

export interface ProgressLogEntry {
  time?: string
  line: string
  level?: string
}

const props = withDefaults(
  defineProps<{
    title: string
    subtitle?: string
    taskId?: string
    progress: number
    currentStep?: string
    completed?: boolean
    phases?: ProgressPhaseStep[]
    logs?: Array<string | ProgressLogEntry>
    showLogs?: boolean
    logTitle?: string
    logEmptyText?: string
    showCopyLogs?: boolean
    showNewTask?: boolean
    newTaskLabel?: string
    cancelLabel?: string
    viewResultsLabel?: string
  }>(),
  {
    subtitle: '',
    taskId: '',
    currentStep: '',
    completed: false,
    phases: () => [],
    logs: () => [],
    showLogs: true,
    logTitle: '实时执行日志',
    logEmptyText: '等待引擎返回阶段输出...',
    showCopyLogs: true,
    showNewTask: false,
    newTaskLabel: '新建排队',
    cancelLabel: '中止任务',
    viewResultsLabel: '查看分析结果',
  }
)

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'start-new'): void
  (e: 'view-results'): void
}>()

const appStore = useAppStore()
const logBoxRef = ref<HTMLElement | null>(null)

const clampedProgress = computed(() =>
  Math.max(0, Math.min(100, Math.round(Number(props.progress) || 0)))
)

const normalizedLogs = computed<ProgressLogEntry[]>(() =>
  props.logs.map((entry) =>
    typeof entry === 'string' ? { line: entry } : entry
  )
)

watch(
  () => props.logs.length,
  async () => {
    await nextTick()
    if (logBoxRef.value) {
      logBoxRef.value.scrollTop = logBoxRef.value.scrollHeight
    }
  }
)

function phaseStateClass(phase: ProgressPhaseStep): string {
  const p = clampedProgress.value
  if (p >= phase.doneAt) return 'is-done'
  if (p >= phase.startAt) return 'is-current'
  return 'is-pending'
}

async function handleCopyLogs(): Promise<void> {
  const text = normalizedLogs.value
    .map((item) => (item.time ? `[${item.time}] ${item.line}` : item.line))
    .join('\n')
  const ok = await copyTextToClipboard(text)
  appStore.showNotification(
    ok ? '控制台日志已复制到剪贴板' : '复制失败，请检查剪贴板权限',
    ok ? 'success' : 'error'
  )
}
</script>

<template>
  <div class="wb-progress-card">
    <div class="wb-prog-header">
      <div class="wb-prog-title-area">
        <div class="wb-prog-spinner" :class="{ 'is-done': completed }" aria-hidden="true"></div>
        <div class="wb-prog-titles">
          <h3 class="wb-prog-title">{{ title }}</h3>
          <div v-if="subtitle || taskId" class="wb-prog-sub">
            <span v-if="subtitle">{{ subtitle }}</span>
            <span v-if="taskId" class="wb-prog-taskid">任务编号: {{ taskId }}</span>
          </div>
        </div>
      </div>

      <div class="wb-prog-actions">
        <BioStatusBadge
          :status="completed ? 'completed' : 'running'"
          :label="`${clampedProgress}%`"
          size="md"
        />
        <button
          v-if="showNewTask && !completed"
          type="button"
          data-testid="wb-progress-new-task"
          class="wb-pbtn"
          @click="emit('start-new')"
        >
          {{ newTaskLabel }}
        </button>
        <button
          v-if="completed"
          type="button"
          data-testid="wb-progress-view-results"
          class="wb-pbtn primary"
          @click="emit('view-results')"
        >
          {{ viewResultsLabel }}
        </button>
        <button
          v-else
          type="button"
          data-testid="wb-progress-cancel"
          class="wb-pbtn danger"
          @click="emit('cancel')"
        >
          {{ cancelLabel }}
        </button>
      </div>
    </div>

    <div class="wb-prog-bar-wrap">
      <div class="wb-prog-bar-meta">
        <span class="wb-prog-step">{{ currentStep || '正在调度计算引擎...' }}</span>
        <span class="wb-prog-pct">{{ clampedProgress }}%</span>
      </div>
      <div class="wb-prog-track" role="progressbar" :aria-valuenow="clampedProgress" aria-valuemin="0" aria-valuemax="100">
        <div
          class="wb-prog-fill"
          :class="{ 'is-done': completed }"
          :style="{ width: `${Math.max(4, clampedProgress)}%` }"
        ></div>
      </div>
    </div>

    <div v-if="phases.length > 0" class="wb-phase-stepper">
      <div
        v-for="phase in phases"
        :key="phase.id"
        class="wb-phase-item"
        :class="phaseStateClass(phase)"
      >
        <div class="wb-phase-dot">
          <svg
            v-if="clampedProgress >= phase.doneAt"
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.8"
            aria-hidden="true"
          >
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <span v-else>{{ phase.id }}</span>
        </div>
        <span class="wb-phase-name">{{ phase.name }}</span>
      </div>
    </div>

    <slot name="extra" />

    <div v-if="showLogs" class="wb-log-panel">
      <div class="wb-log-topbar">
        <span class="wb-log-title">{{ logTitle }}</span>
        <button
          v-if="showCopyLogs && normalizedLogs.length > 0"
          type="button"
          data-testid="wb-progress-copy-logs"
          class="wb-log-copy-btn"
          @click="handleCopyLogs"
        >
          复制日志
        </button>
      </div>
      <div ref="logBoxRef" class="wb-log-body">
        <div v-if="normalizedLogs.length === 0" class="wb-log-empty">
          {{ logEmptyText }}
        </div>
        <div
          v-for="(entry, idx) in normalizedLogs"
          :key="idx"
          class="wb-log-row"
          :class="entry.level"
        >
          <span class="wb-log-idx">{{ entry.time ? `[${entry.time}]` : String(idx + 1).padStart(2, '0') }}</span>
          <span class="wb-log-text">{{ entry.line }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.wb-progress-card {
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 12px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.wb-prog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.wb-prog-title-area {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  flex: 1 1 240px;
}
.wb-prog-spinner {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: 2.5px solid #dbeafe;
  border-top-color: #2563eb;
  animation: bio-spin 0.9s linear infinite;
  flex-shrink: 0;
}
.wb-prog-spinner.is-done {
  animation: none;
  border-color: #bbf7d0;
  background: #16a34a;
}
.wb-prog-titles {
  min-width: 0;
}
.wb-prog-title {
  margin: 0;
  font-size: 15.5px;
  font-weight: 700;
  color: #0f172a;
  word-break: break-word;
}
.wb-prog-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 2px;
  font-size: 12px;
  color: #64748b;
}
.wb-prog-taskid {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11.5px;
}
.wb-prog-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.wb-pbtn {
  height: 32px;
  padding: 0 12px;
  border-radius: 7px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.wb-pbtn:hover {
  border-color: #94a3b8;
  background: #f1f5f9;
}
.wb-pbtn.primary {
  border-color: #16a34a;
  background: #16a34a;
  color: #ffffff;
}
.wb-pbtn.primary:hover {
  background: #15803d;
}
.wb-pbtn.danger {
  border-color: #fecaca;
  background: #fef2f2;
  color: #dc2626;
}
.wb-pbtn.danger:hover {
  background: #fee2e2;
}

.wb-prog-bar-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wb-prog-bar-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  font-size: 12.5px;
}
.wb-prog-step {
  color: #334155;
  font-weight: 500;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wb-prog-pct {
  font-weight: 700;
  color: #2563eb;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.wb-prog-track {
  height: 10px;
  border-radius: 999px;
  background: #e2e8f0;
  overflow: hidden;
}
.wb-prog-fill {
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #2563eb, #0ea5e9);
  transition: width 0.28s ease;
}
.wb-prog-fill.is-done {
  background: linear-gradient(90deg, #16a34a, #22c55e);
}

.wb-phase-stepper {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
  gap: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.wb-phase-item {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-size: 11.5px;
  color: #64748b;
}
.wb-phase-dot {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #e2e8f0;
  color: #475569;
  font-size: 11px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.wb-phase-item.is-done {
  color: #15803d;
}
.wb-phase-item.is-done .wb-phase-dot {
  background: #dcfce7;
  color: #15803d;
}
.wb-phase-item.is-current {
  color: #1d4ed8;
  font-weight: 600;
}
.wb-phase-item.is-current .wb-phase-dot {
  background: #2563eb;
  color: #ffffff;
}
.wb-phase-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wb-log-panel {
  border: 1px solid #1e293b;
  border-radius: 10px;
  overflow: hidden;
  background: #0f172a;
}
.wb-log-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  background: #1e293b;
  color: #cbd5e1;
  font-size: 12px;
  font-weight: 600;
}
.wb-log-copy-btn {
  border: 1px solid #475569;
  background: transparent;
  color: #e2e8f0;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
  cursor: pointer;
}
.wb-log-copy-btn:hover {
  background: #334155;
}
.wb-log-body {
  max-height: 280px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 10px 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.55;
  color: #e2e8f0;
}
.wb-log-empty {
  color: #94a3b8;
  text-align: center;
  padding: 18px 0;
}
.wb-log-row {
  display: flex;
  gap: 8px;
  word-break: break-word;
}
.wb-log-row.warn,
.wb-log-row.warning {
  color: #fcd34d;
}
.wb-log-row.error {
  color: #fca5a5;
}
.wb-log-idx {
  color: #64748b;
  flex-shrink: 0;
  user-select: none;
}
.wb-log-text {
  min-width: 0;
  white-space: pre-wrap;
}
</style>
