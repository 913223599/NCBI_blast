<script setup lang="ts">
/**
 * SyntenyProgress - 共线性分析实时计算进度面板
 */
import type { SyntenyHistoryItem } from '../types'

defineProps<{
  task: SyntenyHistoryItem
}>()

const emit = defineEmits<{
  (e: 'cancel'): void
}>()
</script>

<template>
  <div class="syn-progress-card">
    <div class="p-head">
      <div>
        <h3>正在执行共线性分析：{{ task.task_name }}</h3>
        <p>{{ task.current_step || '正在执行多基因组共线性比对与链化...' }}</p>
      </div>
      <button type="button" class="btn-stop" @click="emit('cancel')">中止分析</button>
    </div>

    <div class="p-bar-track">
      <div class="p-bar-fill" :style="{ width: `${Math.max(4, Math.min(100, task.progress || 5))}%` }"></div>
    </div>
    <div class="p-foot">
      <span>参与基因组：{{ task.genome_count }} 株</span>
      <strong>{{ task.progress || 0 }}%</strong>
    </div>
  </div>
</template>

<style scoped>
.syn-progress-card {
  background: #fff;
  border: 1px solid #bfdbfe;
  border-radius: 10px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.p-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.p-head h3 {
  margin: 0 0 4px;
  font-size: 15px;
  color: #0f172a;
}
.p-head p {
  margin: 0;
  font-size: 12.5px;
  color: #475569;
}
.btn-stop {
  height: 32px;
  padding: 0 12px;
  border: 1px solid #fca5a5;
  background: #fef2f2;
  color: #dc2626;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.p-bar-track {
  height: 10px;
  background: #e2e8f0;
  border-radius: 999px;
  overflow: hidden;
}
.p-bar-fill {
  height: 100%;
  background: linear-gradient(90deg, #2563eb, #0ea5e9);
  transition: width 0.25s ease;
}
.p-foot {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #64748b;
}
</style>
