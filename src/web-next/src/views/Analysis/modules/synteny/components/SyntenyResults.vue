<script setup lang="ts">
/**
 * SyntenyResults - 共线性分析综合结果看板（复用 BioMetricStrip + BioTabs）
 */
import { computed, ref } from 'vue'
import {
  BioAlertBanner,
  BioMetricStrip,
  BioTabs,
  type BioMetricItem,
  type BioTabItem,
} from '../../../../../components/ui'
import type { SyntenyResult } from '../types'
import SyntenyBlocksTable from './SyntenyBlocksTable.vue'
import SyntenyDotplotCanvas from './SyntenyDotplotCanvas.vue'
import SyntenyLinearCanvas from './SyntenyLinearCanvas.vue'
import SyntenyOverviewMatrix from './SyntenyOverviewMatrix.vue'

const props = defineProps<{
  result: SyntenyResult
}>()

const emit = defineEmits<{
  (e: 'send-studio'): void
  (e: 'export-tsv'): void
  (e: 'export-paf'): void
  (e: 'download-reordered', genomeId: string, label: string): void
  (e: 'extract-region', payload: { genomeId: string; label: string; start: number; end: number; contigId?: string }): void
}>()

const activeView = ref<string>('linear')

const metricItems = computed<BioMetricItem[]>(() => [
  {
    key: 'blocks',
    label: '共线性区块',
    value: props.result.summary.total_blocks,
    sub: `正向 ${props.result.summary.collinear_blocks} · 易位 ${props.result.summary.translocation_blocks}`,
    tone: 'blue',
  },
  {
    key: 'inversions',
    label: '倒位区块',
    value: props.result.summary.inversion_blocks,
    sub: '反向互补结构重排',
    tone: 'red',
  },
  {
    key: 'islands',
    label: '特异插入 / 缺失岛',
    value: props.result.summary.island_count,
    sub: '支持一键提取发 BLAST',
    tone: 'amber',
  },
  {
    key: 'coverage',
    label: '平均共线性覆盖度',
    value: `${props.result.summary.mean_coverage_pct}%`,
    sub: '成对共线性覆盖均值',
    tone: 'green',
  },
  {
    key: 'identity',
    label: '平均序列一致度',
    value: `${props.result.summary.mean_identity}%`,
    sub: '区块长度加权一致度',
    tone: 'teal',
  },
])

const viewTabs: BioTabItem[] = [
  { value: 'linear', label: '线性共线性丝带图', testId: 'synteny-tab-linear' },
  { value: 'dotplot', label: '成对点阵图 (Dotplot)', testId: 'synteny-tab-dotplot' },
  { value: 'tables', label: '区块 / 结构变异 / 特异岛表', testId: 'synteny-tab-tables' },
  { value: 'overview', label: 'ANI 汇总与 Contig 重排诊断', testId: 'synteny-tab-overview' },
]
</script>

<template>
  <div class="syn-results">
    <div class="res-header">
      <div class="res-title-box">
        <h2>{{ result.task_name }}</h2>
        <div class="res-sub">
          <span>{{ result.summary.genome_count }} 株基因组</span>
          <span>· 引擎 {{ result.summary.engine_used }}</span>
          <span>· 耗时 {{ result.summary.duration_seconds }}s</span>
          <span v-if="result.summary.reordered_contigs_count > 0 || result.summary.flipped_contigs_count > 0">
            · 重排 {{ result.summary.reordered_contigs_count }} / 翻转 {{ result.summary.flipped_contigs_count }} Contigs
          </span>
        </div>
      </div>

      <div class="res-actions">
        <button
          type="button"
          data-testid="synteny-send-studio-btn"
          class="act-btn primary"
          @click="emit('send-studio')"
        >
          发送到科研绘图工坊出图
        </button>
        <button type="button" class="act-btn" @click="emit('export-tsv')">导出区块表 (TSV)</button>
        <button type="button" class="act-btn" @click="emit('export-paf')">导出 PAF</button>
      </div>
    </div>

    <BioAlertBanner v-if="result.warnings.length > 0" tone="warning">
      <p v-for="(w, idx) in result.warnings" :key="'w-' + idx">{{ w }}</p>
    </BioAlertBanner>

    <BioMetricStrip :items="metricItems" :columns="5" />

    <BioTabs v-model="activeView" :items="viewTabs" aria-label="共线性分析视图" />

    <div class="view-stage">
      <SyntenyLinearCanvas
        v-if="activeView === 'linear'"
        :result="result"
        @extract-region="emit('extract-region', $event)"
      />
      <SyntenyDotplotCanvas
        v-else-if="activeView === 'dotplot'"
        :result="result"
      />
      <SyntenyBlocksTable
        v-else-if="activeView === 'tables'"
        :result="result"
        @extract-region="emit('extract-region', $event)"
      />
      <SyntenyOverviewMatrix
        v-else
        :result="result"
        @download-reordered="(gid, lbl) => emit('download-reordered', gid, lbl)"
      />
    </div>
  </div>
</template>

<style scoped>
.syn-results {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
}
.res-header {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 16px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  min-width: 0;
  box-sizing: border-box;
}
.res-title-box {
  min-width: 0;
  flex: 1 1 280px;
}
.res-title-box h2 {
  margin: 0 0 3px;
  font-size: 15.5px;
  color: #0f172a;
  word-break: break-word;
}
.res-sub {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #64748b;
}
.res-actions {
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
}
.act-btn {
  height: 32px;
  padding: 0 12px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #fff;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.act-btn:hover {
  border-color: #2563eb;
  color: #2563eb;
}
.act-btn.primary {
  border: none;
  background: #0f766e;
  color: #fff;
}
.act-btn.primary:hover {
  background: #115e59;
  color: #fff;
}
.warn-banner {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  padding: 9px 12px;
  border-radius: 8px;
  font-size: 12px;
}
.warn-banner p {
  margin: 0;
}
.view-stage {
  min-height: 300px;
}
</style>
