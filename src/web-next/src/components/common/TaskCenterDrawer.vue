<script setup lang="ts">
/**
 * TaskCenterDrawer - 全局后台任务中心抽屉
 * 聚合 6 大生信计算引擎与 BLAST 队列任务，支持按引擎筛选、实时进度展示、
 * 一键取消、一键跳转对应工作台路由及清理已完成条目。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from '../../locales'
import { useTaskCenterStore, type GlobalTaskItem, type TaskEngine, type TaskStatus } from '../../stores/taskCenter'

const { t } = useI18n()
const taskCenter = useTaskCenterStore()
const router = useRouter() as ReturnType<typeof useRouter> | undefined

type EngineFilter = 'all' | TaskEngine

const selectedEngine = ref<EngineFilter>('all')
const cancellingUids = ref<Set<string>>(new Set())

const engineOptions = computed<Array<{ value: EngineFilter; label: string; count: number }>>(() => {
  const counts = new Map<TaskEngine, number>()
  for (const item of taskCenter.tasks) {
    counts.set(item.engine, (counts.get(item.engine) ?? 0) + 1)
  }

  const engines: TaskEngine[] = [
    'assembly',
    'annotation',
    'phage_discovery',
    'phage_structure',
    'pan_genomics',
    'synteny',
    'phylo',
    'blast',
  ]

  return [
    { value: 'all', label: t('task_center.filter_all'), count: taskCenter.tasks.length },
    ...engines.map((engine) => ({
      value: engine,
      label: t(`task_center.engine.${engine}`),
      count: counts.get(engine) ?? 0,
    })),
  ]
})

const filteredTasks = computed<GlobalTaskItem[]>(() => {
  if (selectedEngine.value === 'all') {
    return taskCenter.tasks
  }
  return taskCenter.tasks.filter((item) => item.engine === selectedEngine.value)
})

const hasFinishedTasks = computed(() =>
  taskCenter.tasks.some((item) => item.status !== 'running' && item.status !== 'queued')
)

function statusLabel(status: TaskStatus): string {
  return t(`task_center.status.${status}`)
}

function engineLabel(engine: TaskEngine): string {
  return t(`task_center.engine.${engine}`)
}

function navigateToTask(item: GlobalTaskItem): void {
  if (router && typeof router.push === 'function') {
    void Promise.resolve(router.push(item.routePath)).catch(() => {
      // 路由跳转异常或无路由上下文时忽略
    })
  }
  taskCenter.closeDrawer()
}

async function handleCancel(item: GlobalTaskItem): Promise<void> {
  if (!item.canCancel || cancellingUids.value.has(item.uid)) return
  const next = new Set(cancellingUids.value)
  next.add(item.uid)
  cancellingUids.value = next
  try {
    await taskCenter.cancelTask(item)
  } finally {
    const updated = new Set(cancellingUids.value)
    updated.delete(item.uid)
    cancellingUids.value = updated
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && taskCenter.drawerOpen) {
    event.preventDefault()
    taskCenter.closeDrawer()
  }
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', handleKeydown)
  }
})

onUnmounted(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleKeydown)
  }
})
</script>

<template>
  <div
    v-if="taskCenter.drawerOpen"
    class="task-drawer-backdrop"
    @click.self="taskCenter.closeDrawer()"
  >
    <aside class="task-drawer" :aria-label="t('task_center.aria_drawer')">
      <header class="drawer-header">
        <div class="drawer-title-group">
          <h2>{{ t('task_center.title') }}</h2>
          <p class="drawer-summary">
            {{ t('task_center.summary', { running: taskCenter.runningCount, queued: taskCenter.queuedCount }) }}
          </p>
        </div>

        <div class="drawer-header-actions">
          <button
            type="button"
            class="drawer-action-btn"
            :disabled="taskCenter.isRefreshing"
            @click="taskCenter.refreshAll()"
          >
            {{ taskCenter.isRefreshing ? t('task_center.refreshing') : t('task_center.refresh') }}
          </button>
          <button
            type="button"
            class="drawer-action-btn"
            :disabled="!hasFinishedTasks"
            @click="taskCenter.clearFinished()"
          >
            {{ t('task_center.clear_finished') }}
          </button>
          <button
            type="button"
            class="drawer-close-btn"
            :aria-label="t('task_center.close_aria')"
            @click="taskCenter.closeDrawer()"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
      </header>

      <div class="engine-filter-bar" role="group" :aria-label="t('task_center.filter_aria')">
        <button
          v-for="opt in engineOptions"
          :key="opt.value"
          type="button"
          class="filter-chip"
          :class="{ active: selectedEngine === opt.value }"
          @click="selectedEngine = opt.value"
        >
          <span>{{ opt.label }}</span>
          <span v-if="opt.count > 0" class="filter-count">{{ opt.count }}</span>
        </button>
      </div>

      <div v-if="taskCenter.lastError" class="drawer-error-banner">
        {{ taskCenter.lastError }}
      </div>

      <div class="drawer-body">
        <div v-if="filteredTasks.length === 0" class="drawer-empty">
          {{ t('task_center.empty') }}
        </div>

        <ul v-else class="task-list">
          <li
            v-for="task in filteredTasks"
            :key="task.uid"
            class="task-card"
            :data-engine="task.engine"
            :data-status="task.status"
          >
            <div class="task-card-top">
              <div class="task-badges">
                <span class="engine-badge">{{ engineLabel(task.engine) }}</span>
                <span class="status-badge" :class="`status-${task.status}`">
                  {{ statusLabel(task.status) }}
                </span>
              </div>
              <span class="task-progress-num">{{ task.progress }}%</span>
            </div>

            <div class="task-name" :title="task.name">{{ task.name }}</div>
            <div class="task-stage" :title="task.stageText">{{ task.stageText }}</div>

            <div class="progress-track" aria-hidden="true">
              <div
                class="progress-fill"
                :class="`status-${task.status}`"
                :style="{ width: `${task.progress}%` }"
              ></div>
            </div>

            <div class="task-card-actions">
              <button
                type="button"
                class="task-goto-btn"
                @click="navigateToTask(task)"
              >
                {{ t('task_center.goto_workspace') }}
              </button>
              <button
                v-if="task.canCancel"
                type="button"
                class="task-cancel-btn"
                :disabled="cancellingUids.has(task.uid)"
                @click="handleCancel(task)"
              >
                {{ cancellingUids.has(task.uid) ? t('task_center.cancelling') : t('task_center.cancel_task') }}
              </button>
            </div>
          </li>
        </ul>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.task-drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 900;
  background: rgba(15, 23, 42, 0.35);
  display: flex;
  justify-content: flex-end;
}

.task-drawer {
  width: min(440px, 94vw);
  height: 100vh;
  background: var(--bg-card, #ffffff);
  color: var(--text-primary, #0f172a);
  border-left: 1px solid var(--border-color, #e2e8f0);
  box-shadow: -8px 0 28px rgba(15, 23, 42, 0.16);
  display: flex;
  flex-direction: column;
}

.drawer-header {
  padding: 16px 18px;
  border-bottom: 1px solid var(--border-color, #e2e8f0);
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.drawer-title-group h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
}

.drawer-summary {
  margin: 4px 0 0;
  font-size: 12px;
  color: #64748b;
}

.drawer-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.drawer-action-btn {
  padding: 5px 10px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  color: #334155;
  cursor: pointer;
}

.drawer-action-btn:hover:not(:disabled) {
  background: #e2e8f0;
}

.drawer-action-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.drawer-close-btn {
  width: 30px;
  height: 30px;
  border-radius: 6px;
  background: transparent;
  border: 1px solid transparent;
  color: #64748b;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.drawer-close-btn:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.engine-filter-bar {
  padding: 10px 18px;
  border-bottom: 1px solid #f1f5f9;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: #f1f5f9;
  color: #475569;
  border: 1px solid transparent;
  cursor: pointer;
}

.filter-chip:hover {
  background: #e2e8f0;
}

.filter-chip.active {
  background: #eff6ff;
  color: #1d4ed8;
  border-color: #bfdbfe;
}

.filter-count {
  background: rgba(15, 23, 42, 0.08);
  border-radius: 999px;
  padding: 0 5px;
  font-size: 10px;
}

.drawer-error-banner {
  margin: 10px 18px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 12px;
}

.drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 18px;
}

.drawer-empty {
  text-align: center;
  color: #94a3b8;
  padding: 48px 16px;
  font-size: 13px;
}

.task-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.task-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.task-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.task-badges {
  display: flex;
  align-items: center;
  gap: 6px;
}

.engine-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #334155;
}

.status-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
}

.status-badge.status-running {
  background: #dbeafe;
  color: #1d4ed8;
}

.status-badge.status-queued {
  background: #fef3c7;
  color: #b45309;
}

.status-badge.status-completed {
  background: #d1fae5;
  color: #047857;
}

.status-badge.status-failed {
  background: #fee2e2;
  color: #b91c1c;
}

.status-badge.status-cancelled {
  background: #f1f5f9;
  color: #64748b;
}

.task-progress-num {
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: #334155;
}

.task-name {
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.task-stage {
  font-size: 12px;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.progress-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: #e2e8f0;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: 999px;
  background: #2563eb;
  transition: width 0.2s ease;
}

.progress-fill.status-queued {
  background: #f59e0b;
}

.progress-fill.status-completed {
  background: #10b981;
}

.progress-fill.status-failed {
  background: #ef4444;
}

.progress-fill.status-cancelled {
  background: #94a3b8;
}

.task-card-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 2px;
}

.task-goto-btn {
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1d4ed8;
  cursor: pointer;
}

.task-goto-btn:hover {
  background: #dbeafe;
}

.task-cancel-btn {
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  cursor: pointer;
}

.task-cancel-btn:hover:not(:disabled) {
  background: #fee2e2;
}

.task-cancel-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
