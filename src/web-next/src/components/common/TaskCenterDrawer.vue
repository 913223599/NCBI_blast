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
  background: #ffffff;
  border: 1px solid #cbd5e1;
  color: #334155;
  cursor: pointer;
}
.drawer-action-btn:hover:not(:disabled) {
  border-color: #3b82f6;
  color: #2563eb;
}
.drawer-action-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.engine-filter-bar {
  padding: 10px 16px;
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
.filter-chip:hover { background: #e2e8f0; }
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
.progress-fill.status-queued { background: #f59e0b; }
.progress-fill.status-completed { background: #10b981; }
.progress-fill.status-failed { background: #ef4444; }
.progress-fill.status-cancelled { background: #94a3b8; }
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
.task-goto-btn:hover { background: #dbeafe; }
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
.task-cancel-btn:hover:not(:disabled) { background: #fee2e2; }
.task-cancel-btn:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
