<script setup lang="ts">
/**
 * SyntenyHistoryPanel - 基因组共线性分析历史任务侧栏
 */
import { computed, ref } from 'vue'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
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

function statusClass(status: SyntenyHistoryItem['status']): string {
  if (status === 'completed') return 'badge-ok'
  if (status === 'running') return 'badge-run'
  if (status === 'queued' || status === 'pending') return 'badge-wait'
  if (status === 'failed') return 'badge-err'
  return 'badge-cancel'
}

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
  if (val) {
    emit('rename', taskId, val)
  }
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
  if (ok) {
    emit('delete', item.task_id)
  }
}
</script>

<template>
  <div class="syn-history">
    <div class="syn-hist-toolbar">
      <input
        v-model="searchQuery"
        type="text"
        class="syn-hist-search"
        placeholder="搜索共线性分析历史..."
      />
      <button
        type="button"
        class="syn-icon-btn"
        :class="{ spinning: isLoading }"
        title="刷新历史记录"
        @click="emit('refresh')"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M23 4v6h-6M1 20v-6h6" />
          <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
        </svg>
      </button>
    </div>

    <div v-if="filteredTasks.length === 0" class="syn-hist-empty">
      <p>暂无共线性分析历史</p>
      <small>在右侧选择 2 条以上拼接或注释基因组即可开始比较</small>
    </div>

    <div v-else class="syn-hist-list">
      <div
        v-for="item in filteredTasks"
        :key="item.task_id"
        class="syn-hist-card"
        :class="{ active: item.task_id === activeId }"
        role="button"
        tabindex="0"
        @click="emit('select', item)"
        @keydown.enter.prevent="emit('select', item)"
      >
        <div class="card-head">
          <input
            v-if="editingTaskId === item.task_id"
            v-model="editingName"
            type="text"
            class="rename-input"
            @click.stop
            @blur="commitRename(item.task_id)"
            @keydown="handleRenameKeydown($event, item.task_id)"
          />
          <span v-else class="card-title" :title="item.task_name">{{ item.task_name }}</span>
          <span class="status-pill" :class="statusClass(item.status)">{{ statusText(item) }}</span>
        </div>

        <div class="card-meta">
          <span>{{ item.genome_count }} 株基因组</span>
          <span v-if="item.summary?.total_blocks !== undefined">· {{ item.summary.total_blocks }} 区块</span>
          <span v-if="item.summary?.inversion_blocks" class="inv-tag">倒位 {{ item.summary.inversion_blocks }}</span>
        </div>

        <div class="card-foot" @click.stop>
          <span class="time-label">{{ (item.created_at || '').slice(5, 16) }}</span>
          <div class="foot-actions">
            <button
              v-if="item.status === 'running' || item.status === 'queued'"
              type="button"
              class="mini-act warn"
              @click="emit('cancel', item.task_id)"
            >
              取消
            </button>
            <button
              type="button"
              class="mini-act"
              title="复用到新建配置"
              @click="emit('reuse', item)"
            >
              复用
            </button>
            <button
              type="button"
              class="mini-act"
              title="重命名"
              @click="beginRename(item)"
            >
              改名
            </button>
            <button
              type="button"
              class="mini-act danger"
              title="删除记录"
              @click="handleDelete(item)"
            >
              删除
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.syn-history {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.syn-hist-toolbar {
  display: flex;
  gap: 6px;
  padding: 10px 10px 8px;
  border-bottom: 1px solid #f1f5f9;
}
.syn-hist-search {
  flex: 1;
  min-width: 0;
  height: 30px;
  padding: 0 9px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-size: 12px;
}
.syn-icon-btn {
  width: 30px;
  height: 30px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #fff;
  color: #64748b;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.syn-icon-btn:hover {
  border-color: #3b82f6;
  color: #2563eb;
}
.syn-icon-btn.spinning svg {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
.syn-hist-empty {
  padding: 28px 14px;
  text-align: center;
  color: #94a3b8;
  font-size: 12px;
}
.syn-hist-empty p {
  margin: 0 0 4px;
  font-weight: 600;
  color: #64748b;
}
.syn-hist-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.syn-hist-card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 9px 10px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 5px;
  transition: border-color 0.15s, background-color 0.15s;
}
.syn-hist-card:hover {
  border-color: #93c5fd;
}
.syn-hist-card.active {
  border-color: #2563eb;
  background: #eff6ff;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.card-title {
  font-size: 12.5px;
  font-weight: 600;
  color: #0f172a;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}
.rename-input {
  flex: 1;
  min-width: 0;
  height: 24px;
  font-size: 12px;
  padding: 0 6px;
  border: 1px solid #2563eb;
  border-radius: 4px;
}
.status-pill {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  white-space: nowrap;
}
.badge-ok { background: #dcfce7; color: #15803d; }
.badge-run { background: #dbeafe; color: #1d4ed8; }
.badge-wait { background: #fef9c3; color: #a16207; }
.badge-err { background: #fee2e2; color: #b91c1c; }
.badge-cancel { background: #f1f5f9; color: #64748b; }
.card-meta {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: #64748b;
}
.inv-tag {
  background: #fee2e2;
  color: #b91c1c;
  padding: 0 5px;
  border-radius: 3px;
  font-size: 10px;
  font-weight: 600;
}
.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}
.time-label {
  font-size: 10.5px;
  color: #94a3b8;
}
.foot-actions {
  display: flex;
  gap: 4px;
}
.mini-act {
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  color: #475569;
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  cursor: pointer;
}
.mini-act:hover {
  border-color: #3b82f6;
  color: #2563eb;
}
.mini-act.warn:hover {
  border-color: #d97706;
  color: #b45309;
}
.mini-act.danger:hover {
  border-color: #ef4444;
  color: #dc2626;
}
</style>
