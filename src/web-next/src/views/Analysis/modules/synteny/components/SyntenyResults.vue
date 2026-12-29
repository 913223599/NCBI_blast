<script setup lang="ts">
/**
 * SyntenyResults - 共线性分析综合结果看板（线性图 / 点阵图 / 区块与特异岛表 / 矩阵与重排诊断）
 */
import { ref } from 'vue'
import type { SyntenyResult } from '../types'
import SyntenyLinearCanvas from './SyntenyLinearCanvas.vue'
import SyntenyDotplotCanvas from './SyntenyDotplotCanvas.vue'
import SyntenyBlocksTable from './SyntenyBlocksTable.vue'
import SyntenyOverviewMatrix from './SyntenyOverviewMatrix.vue'

defineProps<{
  result: SyntenyResult
}>()

const emit = defineEmits<{
  (e: 'send-studio'): void
  (e: 'export-tsv'): void
  (e: 'export-paf'): void
  (e: 'download-reordered', genomeId: string, label: string): void
  (e: 'extract-region', payload: { genomeId: string; label: string; start: number; end: number; contigId?: string }): void
}>()

const activeView = ref<'linear' | 'dotplot' | 'tables' | 'overview'>('linear')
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

    <div v-if="result.warnings.length > 0" class="warn-banner">
      <p v-for="(w, idx) in result.warnings" :key="'w-' + idx">{{ w }}</p>
    </div>

    <!-- 5 宫格核心统计指标 -->
    <div class="metrics-strip">
      <div class="m-card blue">
        <span class="m-lbl">共线性区块</span>
        <strong class="m-val">{{ result.summary.total_blocks }}</strong>
        <small>正向 {{ result.summary.collinear_blocks }} · 易位 {{ result.summary.translocation_blocks }}</small>
      </div>
      <div class="m-card red">
        <span class="m-lbl">倒位区块</span>
        <strong class="m-val">{{ result.summary.inversion_blocks }}</strong>
        <small>反向互补结构重排</small>
      </div>
      <div class="m-card amber">
        <span class="m-lbl">特异插入 / 缺失岛</span>
        <strong class="m-val">{{ result.summary.island_count }}</strong>
        <small>支持一键提取发 BLAST</small>
      </div>
      <div class="m-card green">
        <span class="m-lbl">平均共线性覆盖度</span>
        <strong class="m-val">{{ result.summary.mean_coverage_pct }}%</strong>
        <small>成对共线性覆盖均值</small>
      </div>
      <div class="m-card teal">
        <span class="m-lbl">平均序列一致度</span>
        <strong class="m-val">{{ result.summary.mean_identity }}%</strong>
        <small>区块长度加权一致度</small>
      </div>
    </div>

    <!-- 4 视图导航标签页 -->
    <div class="view-tabs" role="tablist" aria-label="共线性分析视图">
      <button
        type="button"
        role="tab"
        data-testid="synteny-tab-linear"
        class="v-tab"
        :aria-selected="activeView === 'linear'"
        @click="activeView = 'linear'"
      >
        线性共线性丝带图
      </button>
      <button
        type="button"
        role="tab"
        data-testid="synteny-tab-dotplot"
        class="v-tab"
        :aria-selected="activeView === 'dotplot'"
        @click="activeView = 'dotplot'"
      >
        成对点阵图 (Dotplot)
      </button>
      <button
        type="button"
        role="tab"
        data-testid="synteny-tab-tables"
        class="v-tab"
        :aria-selected="activeView === 'tables'"
        @click="activeView = 'tables'"
      >
        区块 / 结构变异 / 特异岛表
      </button>
      <button
        type="button"
        role="tab"
        data-testid="synteny-tab-overview"
        class="v-tab"
        :aria-selected="activeView === 'overview'"
        @click="activeView = 'overview'"
      >
        ANI 汇总与 Contig 重排诊断
      </button>
    </div>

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
.metrics-strip {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 1080px) {
  .metrics-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.m-card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-left: 3px solid #2563eb;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.m-card.red { border-left-color: #dc2626; }
.m-card.amber { border-left-color: #d97706; }
.m-card.green { border-left-color: #16a34a; }
.m-card.teal { border-left-color: #0d9488; }
.m-lbl {
  font-size: 11px;
  color: #64748b;
  font-weight: 600;
}
.m-val {
  font-size: 19px;
  color: #0f172a;
}
.m-card small {
  font-size: 10.5px;
  color: #94a3b8;
}
.view-tabs {
  display: flex;
  gap: 6px;
  border-bottom: 1px solid #e2e8f0;
  overflow-x: auto;
}
.v-tab {
  position: relative;
  border: none;
  background: transparent;
  padding: 9px 14px;
  font-size: 13px;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
  white-space: nowrap;
}
.v-tab[aria-selected='true'] {
  color: #2563eb;
}
.v-tab[aria-selected='true']::after {
  content: '';
  position: absolute;
  inset: auto 6px 0;
  border-block-end: 2.5px solid #2563eb;
}
.view-stage {
  min-height: 300px;
}
</style>
