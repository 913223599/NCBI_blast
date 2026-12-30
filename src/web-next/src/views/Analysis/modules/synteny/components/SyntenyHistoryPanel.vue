<script setup lang="ts">
/**
 * SyntenyHistoryPanel - 基因组共线性分析历史任务侧栏
 * 复用 WorkbenchHistoryList + WorkbenchHistoryCard。
 */
import { computed, ref } from 'vue'
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../../../components/workbench'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import type { SyntenyHistoryItem } from '../types'

const props = defineProps<{
  tasks: SyntenyHistoryItem[]
  activeId: string
  isLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'select', task: SyntenyHistoryItem): void
  (e: 'rename', taskId: string, newName: string): void
  (e: 'reuse', task: SyntenyHistoryItem): void
  (e: 'delete', taskId: string): void
  (e: 'cancel', taskId: string): void
  (e: 'refresh'): void
}>()

const { confirm: openConfirmDialog } = useConfirmDialog()
const searchQuery = ref('')
const editingTaskId = ref<string | null>(null)
const editingName = ref('')

const filteredTasks = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return props.tasks
  return props.tasks.filter(
    (t) =>
      (t.task_name || '').toLowerCase().includes(q) ||
      (t.task_id || '').toLowerCase().includes(q)
  )
})

function statusText(item: SyntenyHistoryItem): string {
  if (item.status === 'completed') return '已完成'
  if (item.status === 'running') return `${item.progress || 0}%`
  if (item.status === 'queued' || item.status === 'pending') {
    return item.queue_position ? `排队 #${item.queue_position}` : '排队中'
  }
  if (item.status === 'failed') return '失败'
  return '已取消'
}

function beginRename(item: SyntenyHistoryItem): void {
  editingTaskId.value = item.task_id
  editingName.value = item.task_name || item.task_id
}

function commitRename(taskId: string): void {
  const val = editingName.value.trim()
  editingTaskId.value = null
  if (val) emit('rename', taskId, val)
}

function handleRenameKeydown(event: KeyboardEvent, taskId: string): void {
  if (event.key === 'Escape') {
    editingTaskId.value = null
    return
  }
  if (shouldSubmitOnEnter(event)) {
    event.preventDefault()
    commitRename(taskId)
  }
}

async function handleDelete(item: SyntenyHistoryItem): Promise<void> {
  const ok = await openConfirmDialog({
    title: '删除共线性分析记录',
    message: `确认删除「${item.task_name || item.task_id}」及其结果文件？此操作不可撤销。`,
    confirmText: '确认删除',
    danger: true,
  })
  if (ok) emit('delete', item.task_id)
}
</script>

<template>
  <div class="syn-history-wrap">
    <WorkbenchHistoryList
      v-model:search="searchQuery"
      :count="filteredTasks.length"
      :show-search="true"
      search-placeholder="搜索共线性分析历史..."
      :is-loading="isLoading"
      empty-title="暂无共线性分析历史"
      empty-description="在右侧选择 2 条以上拼接或注释基因组即可开始比较"
      @refresh="emit('refresh')"
    >
      <WorkbenchHistoryCard
        v-for="item in filteredTasks"
        :key="item.task_id"
        :title="item.task_name"
        :status="item.status"
        :status-label="statusText(item)"
        :active="item.task_id === activeId"
        :progress="item.progress"
        :time-text="(item.created_at || '').slice(5, 16)"
        @select="emit('select', item)"
      >
        <template v-if="editingTaskId === item.task_id" #title>
          <input
            v-model="editingName"
            type="text"
            class="syn-rename-input"
            @click.stop
            @blur="commitRename(item.task_id)"
            @keydown="handleRenameKeydown($event, item.task_id)"
          />
        </template>

        <template #badges>
          <span class="syn-chip">{{ item.genome_count }} 株基因组</span>
          <span v-if="item.summary?.total_blocks !== undefined" class="syn-chip">
            {{ item.summary.total_blocks }} 区块
          </span>
          <span v-if="item.summary?.inversion_blocks" class="syn-chip inv">
            倒位 {{ item.summary.inversion_blocks }}
          </span>
        </template>

        <template #actions>
          <button
            v-if="item.status === 'running' || item.status === 'queued'"
            type="button"
            class="mini-act warn"
            @click="emit('cancel', item.task_id)"
          >
            取消
          </button>
          <button type="button" class="mini-act" title="复用到新建配置" @click="emit('reuse', item)">
            复用
          </button>
          <button type="button" class="mini-act" title="重命名" @click="beginRename(item)">
            改名
          </button>
          <button type="button" class="mini-act danger" title="删除记录" @click="handleDelete(item)">
            删除
          </button>
        </template>
      </WorkbenchHistoryCard>
    </WorkbenchHistoryList>
  </div>
</template>

<style scoped>
.syn-history-wrap {
  padding: 8px;
  min-width: 0;
  box-sizing: border-box;
}
.syn-rename-input {
  width: 100%;
  min-width: 0;
  height: 24px;
  padding: 0 6px;
  border: 1px solid var(--accent-blue);
  border-radius: var(--radius-xs);
  font-size: 12px;
  color: var(--text-strong);
  background: var(--bg-card);
  box-sizing: border-box;
}
.syn-chip {
  font-size: 10.5px;
  color: var(--text-secondary);
  background: var(--bg-subtle);
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  white-space: nowrap;
}
.syn-chip.inv {
  background: var(--tone-error-bg);
  color: var(--tone-error-fg);
  font-weight: 600;
}
.mini-act {
  border: 1px solid var(--border-color);
  background: var(--bg-card);
  color: var(--text-secondary);
  font-size: 10.5px;
  line-height: 1.4;
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
}
.mini-act:hover {
  border-color: var(--accent-blue-border);
  color: var(--accent-blue);
}
.mini-act.warn {
  color: var(--tone-warning-fg);
  border-color: var(--tone-warning-border);
  background: var(--tone-warning-bg);
}
.mini-act.danger {
  color: var(--tone-error-fg);
  border-color: var(--tone-error-border);
}
</style>
