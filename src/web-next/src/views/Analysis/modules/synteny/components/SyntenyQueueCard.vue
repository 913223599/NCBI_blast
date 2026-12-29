<script setup lang="ts">
/**
 * SyntenyQueueCard - 共线性分析排队等待与队列控制卡片
 */
import type { SyntenyHistoryItem, SyntenyQueueSnapshot } from '../types'

defineProps<{
  task: SyntenyHistoryItem
  queueStatus: SyntenyQueueSnapshot
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'pause'): void
  (e: 'resume'): void
  (e: 'new-task'): void
}>()
</script>

<template>
  <div class="syn-queue-card">
    <div class="q-head">
      <div>
        <h3>{{ task.task_name }}</h3>
        <p>共 {{ task.genome_count }} 条基因组正在排队等待执行，当前位次 #{{ task.queue_position || 1 }}</p>
      </div>
      <span class="q-badge" :class="{ paused: queueStatus.is_paused }">
        {{ queueStatus.is_paused ? '队列已挂起' : '排队等待中' }}
      </span>
    </div>

    <div class="q-actions">
      <button
        v-if="!queueStatus.is_paused"
        type="button"
        class="btn-sec"
        @click="emit('pause')"
      >
        挂起队列
      </button>
      <button
        v-else
        type="button"
        class="btn-pri"
        @click="emit('resume')"
      >
        恢复派发
      </button>
      <button type="button" class="btn-sec" @click="emit('new-task')">继续新建任务</button>
      <button type="button" class="btn-danger" @click="emit('cancel')">取消排队</button>
    </div>
  </div>
</template>

<style scoped>
.syn-queue-card {
  background: #fff;
  border: 1px solid #fde68a;
  border-radius: 10px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.q-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.q-head h3 {
  margin: 0 0 4px;
  font-size: 15px;
  color: #0f172a;
}
.q-head p {
  margin: 0;
  font-size: 12.5px;
  color: #64748b;
}
.q-badge {
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
  background: #fef9c3;
  color: #a16207;
}
.q-badge.paused {
  background: #fee2e2;
  color: #b91c1c;
}
.q-actions {
  display: flex;
  gap: 8px;
}
.btn-pri,
.btn-sec,
.btn-danger {
  height: 32px;
  padding: 0 12px;
  border-radius: 6px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.btn-pri { border: none; background: #2563eb; color: #fff; }
.btn-sec { border: 1px solid #cbd5e1; background: #fff; color: #334155; }
.btn-danger { border: 1px solid #fca5a5; background: #fef2f2; color: #dc2626; }
</style>
