<script setup lang="ts">
/**
 * TaskCenterDrawer - 全局后台任务中心抽屉
 * 复用 BioDrawer + BioStatusBadge + BioAlertBanner + BioEmptyState。
 */
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from '../../locales'
import {
  useTaskCenterStore,
  type GlobalTaskItem,
  type TaskEngine,
  type TaskStatus,
} from '../../stores/taskCenter'
import { BioAlertBanner, BioDrawer, BioEmptyState, BioStatusBadge } from '../ui'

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
  if (selectedEngine.value === 'all') return taskCenter.tasks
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
      // 无路由上下文时忽略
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
</script>

<template>
  <BioDrawer
    :open="taskCenter.drawerOpen"
    :title="t('task_center.title')"
    :subtitle="t('task_center.summary', { running: taskCenter.runningCount, queued: taskCenter.queuedCount })"
    size="md"
    :body-padding="false"
    @close="taskCenter.closeDrawer()"
  >
    <template #header-actions>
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
    </template>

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

    <div v-if="taskCenter.lastError" class="tc-err-wrap">
      <BioAlertBanner tone="error" :message="taskCenter.lastError" :compact="true" />
    </div>

    <div class="tc-list-body">
      <BioEmptyState
        v-if="filteredTasks.length === 0"
        :title="t('task_center.empty')"
        icon="history"
      />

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
              <BioStatusBadge :status="task.status" :label="statusLabel(task.status)" size="xs" />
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
            <button type="button" class="task-goto-btn" @click="navigateToTask(task)">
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
  </BioDrawer>
</template>

<style scoped>
.drawer-action-btn {
  padding: 4px 9px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  background: var(--bg-card);
  border: 1px solid var(--border-strong);
  color: var(--bio-slate-700);
  cursor: pointer;
}
.drawer-action-btn:hover:not(:disabled) {
  border-color: var(--bio-blue-500);
  color: var(--accent-blue);
}
.drawer-action-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.engine-filter-bar {
  padding: 10px 16px;
  border-bottom: 1px solid var(--border-light);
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
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border: 1px solid transparent;
  cursor: pointer;
}
.filter-chip:hover { background: var(--border-color); }
.filter-chip.active {
  background: var(--accent-blue-soft);
  color: var(--accent-blue-hover);
  border-color: var(--accent-blue-border);
}
.filter-count {
  background: rgba(15, 23, 42, 0.08);
  border-radius: 999px;
  padding: 0 5px;
  font-size: 10px;
}
.tc-err-wrap {
  padding: 10px 16px 0;
}
.tc-list-body {
  padding: 14px 16px;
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
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 12px;
  background: var(--bg-card);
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
  background: var(--bg-subtle);
  color: var(--bio-slate-700);
}
.task-progress-num {
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--bio-slate-700);
}
.task-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.task-stage {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.progress-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: var(--border-color);
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--accent-blue);
  transition: width 0.2s ease;
}
.progress-fill.status-queued { background: var(--tone-warning-accent); }
.progress-fill.status-completed { background: var(--accent-green); }
.progress-fill.status-failed { background: var(--accent-red); }
.progress-fill.status-cancelled { background: var(--text-subtle); }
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
  background: var(--accent-blue-soft);
  border: 1px solid var(--accent-blue-border);
  color: var(--accent-blue-hover);
  cursor: pointer;
}
.task-goto-btn:hover { background: var(--status-running-bg); }
.task-cancel-btn {
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 600;
  background: var(--tone-error-bg);
  border: 1px solid var(--tone-error-border);
  color: var(--tone-error-fg);
  cursor: pointer;
}
.task-cancel-btn:hover:not(:disabled) { background: var(--status-failed-bg); }
.task-cancel-btn:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
