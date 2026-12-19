<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'
import HistoryPanel from './HistoryPanel.vue'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'opened-job'): void
}>()

function onKeydown(e: KeyboardEvent): void {
  if (props.open && e.key === 'Escape') {
    emit('close')
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div v-if="props.open" class="drawer-backdrop" @click.self="emit('close')">
    <aside class="drawer-panel" data-testid="phylo-history-drawer">
      <div class="drawer-head">
        <h3 class="drawer-title">历史任务记录</h3>
        <button type="button" class="close-btn" @click="emit('close')">关闭</button>
      </div>
      <div class="drawer-body">
        <HistoryPanel @opened-job="emit('opened-job')" />
      </div>
    </aside>
  </div>
</template>

<style scoped>
.drawer-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.28);
  z-index: 60;
  display: flex;
  justify-content: flex-end;
}

.drawer-panel {
  width: min(400px, 92vw);
  height: 100%;
  background: #ffffff;
  border-left: 1px solid #cbd5e1;
  box-shadow: -8px 0 28px rgba(15, 23, 42, 0.14);
  display: flex;
  flex-direction: column;
}

.drawer-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 16px;
  border-bottom: 1px solid #e2e8f0;
}

.drawer-title {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: #0f172a;
}

.close-btn {
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #f8fafc;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.close-btn:hover {
  border-color: #0f766e;
  color: #0f766e;
}

.drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 14px;
}
</style>
