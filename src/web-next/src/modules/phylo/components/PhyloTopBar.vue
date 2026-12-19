<script setup lang="ts">
import SendToMenu from '../../../components/common/SendToMenu.vue'
import type { ArtifactInput } from '../../../stores/workflowBus'
import type { WorkbenchMode } from '../types/phylo'

export type PhyloStepId = 'input' | 'strategy' | 'execute' | 'review'

const props = defineProps<{
  workbenchMode: WorkbenchMode
  activeStep: PhyloStepId
  unlockedMap: Record<PhyloStepId, boolean>
  sequenceCount: number
  historyCount: number
  sidebarOpen: boolean
  sendToArtifact: ArtifactInput
}>()

const emit = defineEmits<{
  (e: 'change-mode', mode: WorkbenchMode): void
  (e: 'select-step', step: PhyloStepId): void
  (e: 'toggle-sidebar'): void
  (e: 'open-history'): void
}>()

const STEP_ITEMS: Array<{ id: PhyloStepId; label: string }> = [
  { id: 'input', label: '1. 序列与样本' },
  { id: 'strategy', label: '2. 参考与策略' },
  { id: 'execute', label: '3. 构树执行' },
  { id: 'review', label: '4. 审阅与出图' },
]
</script>

<template>
  <header class="phylo-topbar">
    <div class="tb-left">
      <button
        type="button"
        class="sidebar-toggle-btn"
        :class="{ active: props.sidebarOpen }"
        data-testid="phylo-toggle-sidebar-btn"
        :title="props.sidebarOpen ? '收起左侧工作栏，扩大画布视野' : '展开左侧工作栏'"
        @click="emit('toggle-sidebar')"
      >
        {{ props.sidebarOpen ? '收起栏' : '展开栏' }}
      </button>

      <div class="mode-switch" role="tablist" aria-label="构树工作流模式">
        <button
          type="button"
          class="mode-btn"
          :class="{ active: props.workbenchMode === 'phage_taxonomy' }"
          @click="emit('change-mode', 'phage_taxonomy')"
        >
          噬菌体分类
        </button>
        <button
          type="button"
          class="mode-btn"
          :class="{ active: props.workbenchMode === 'general' }"
          @click="emit('change-mode', 'general')"
        >
          通用构树
        </button>
      </div>

      <nav class="stepper" aria-label="构树流程步骤">
        <button
          v-for="step in STEP_ITEMS"
          :key="step.id"
          type="button"
          class="step-btn"
          :class="{
            active: props.activeStep === step.id,
            locked: !props.unlockedMap[step.id],
          }"
          :disabled="!props.unlockedMap[step.id]"
          :data-testid="`phylo-step-btn-${step.id}`"
          @click="emit('select-step', step.id)"
        >
          {{ step.label }}
        </button>
      </nav>
    </div>

    <div class="tb-right">
      <span v-if="props.sequenceCount > 0" class="seq-chip">
        {{ props.sequenceCount }} 条序列
      </span>
      <SendToMenu :artifact="props.sendToArtifact" />
      <button
        type="button"
        class="history-btn"
        data-testid="phylo-open-history-btn"
        @click="emit('open-history')"
      >
        历史任务 ({{ props.historyCount }})
      </button>
    </div>
  </header>
</template>

<style scoped>
.phylo-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 12px;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  flex-shrink: 0;
  flex-wrap: wrap;
}

.tb-left,
.tb-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.sidebar-toggle-btn {
  padding: 4px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #f8fafc;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.sidebar-toggle-btn:hover,
.sidebar-toggle-btn.active {
  border-color: #0f766e;
  color: #0f766e;
  background: #f0fdfa;
}

.mode-switch {
  display: inline-flex;
  background: #f1f5f9;
  padding: 2px;
  border-radius: 7px;
  border: 1px solid #e2e8f0;
}

.mode-btn {
  border: none;
  background: transparent;
  padding: 3px 9px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}

.mode-btn.active {
  background: #ffffff;
  color: #0f766e;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.stepper {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.step-btn {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.step-btn:hover:not(:disabled) {
  border-color: #2563eb;
  color: #1d4ed8;
}

.step-btn.active {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.step-btn.locked,
.step-btn:disabled {
  opacity: 0.48;
  cursor: not-allowed;
}

.seq-chip {
  font-size: 11px;
  font-weight: 600;
  color: #0f766e;
  background: #f0fdfa;
  border: 1px solid #99f6e4;
  padding: 2px 8px;
  border-radius: 999px;
}

.history-btn {
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.history-btn:hover {
  border-color: #0f766e;
  color: #0f766e;
  background: #f0fdfa;
}
</style>
