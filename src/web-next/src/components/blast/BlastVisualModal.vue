<script setup lang="ts">
/**
 * BlastVisualModal - 序列比对与变异指纹图谱弹窗（复用 BioDialog + BioEmptyState）
 */
import { BioDialog, BioEmptyState } from '../ui'
import AlignmentMap, { type Hit } from './AlignmentMap.vue'

export interface BlastVisualData {
  query_name: string
  query_length: number
  hits: Hit[]
  error?: string
}

defineProps<{
  show: boolean
  loading: boolean
  data: BlastVisualData | null
  sortMode: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'update:sortMode', mode: string): void
  (e: 'fetchData'): void
}>()
</script>

<template>
  <BioDialog
    :open="show"
    size="full"
    :body-padding="false"
    @close="emit('close')"
  >
    <template #header>
      <div class="visual-header-row">
        <div class="header-title-group">
          <div class="header-icon-box" aria-hidden="true">
            <svg class="header-svg-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path stroke-linecap="round" stroke-linejoin="round" d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z" />
            </svg>
          </div>
          <div>
            <h1 class="visual-title">序列比对与变异指纹图谱</h1>
            <p class="header-sub">BLAST 多序列比对覆盖度、单碱基突变 (SNP) 与逐位对齐分析</p>
          </div>
        </div>

        <div class="modal-controls">
          <span class="label">排序规则:</span>
          <select
            :value="sortMode"
            class="mini-select"
            @change="emit('update:sortMode', ($event.target as HTMLSelectElement).value); emit('fetchData')"
          >
            <option value="evalue">按 E-value (显著性)</option>
            <option value="score">按 Bit-Score (得分)</option>
            <option value="start">按起始位点 (坐标)</option>
          </select>
        </div>
      </div>
    </template>

    <div class="visual-modal-body">
      <div v-if="loading" class="visual-loading">
        <div class="spinner" aria-hidden="true"></div>
        <p>正在精准解析原始 XML 与变异位点指纹...</p>
      </div>
      <AlignmentMap
        v-else-if="data"
        :query-name="data.query_name"
        :query-length="data.query_length"
        :hits="data.hits"
      />
      <BioEmptyState v-else title="未找到有效的比对记录" icon="search" />
    </div>
  </BioDialog>
</template>

<style scoped>
.visual-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.header-title-group {
  display: flex;
  align-items: center;
  gap: 12px;
}
.header-icon-box {
  width: 36px;
  height: 36px;
  background: #eff6ff;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #2563eb;
  flex-shrink: 0;
}
.header-svg-icon {
  width: 20px;
  height: 20px;
}
.visual-title {
  font-size: 1rem;
  font-weight: 700;
  color: #0f172a;
  margin: 0;
}
.header-sub {
  font-size: 0.72rem;
  color: #64748b;
  margin: 2px 0 0 0;
}
.modal-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}
.modal-controls .label {
  font-size: 0.78rem;
  color: #64748b;
  font-weight: 600;
}
.mini-select {
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 5px 10px;
  font-size: 0.78rem;
  color: #1e293b;
  font-weight: 600;
  cursor: pointer;
}
.visual-modal-body {
  padding: 16px;
  background: #f1f5f9;
  min-height: 460px;
  display: flex;
  flex-direction: column;
}
.visual-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 80px 0;
  color: #64748b;
  gap: 14px;
}
.spinner {
  width: 40px;
  height: 40px;
  border: 3px solid #e2e8f0;
  border-top-color: #2563eb;
  border-radius: 50%;
  animation: bio-spin 0.9s linear infinite;
}
</style>
