<script setup lang="ts">
import { computed } from 'vue'
import { BioEmptyState } from '../../../components/ui'
import { phyloApi } from '../api/phyloApi'
import { formatFileSize, groupPublicationFiguresByLayout } from '../core/FigurePreviewHelper'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { PublicationFormatType } from '../types/phylo'
import ItolIntegrationSection from './ItolIntegrationSection.vue'

const store = usePhyloStore()

const hasJob = computed(() => Boolean(store.currentJob?.newick))
const pubCfg = store.publicationConfig
const layoutGroups = computed(() => groupPublicationFiguresByLayout(store.availablePublicationFigures))

const themeLabels: Record<string, string> = {
  nature: 'Nature',
  lancet: 'Lancet',
  okabe_ito: 'Okabe-Ito',
  monochrome: '黑白',
}

const fontLabels: Record<string, string> = {
  'sans-serif': 'Sans-serif',
  serif: 'Serif',
  monospace: 'Monospace',
}

const labelFmtLabels: Record<string, string> = {
  name_acc: '名称+编号',
  name: '仅名称',
  accession: '仅编号',
}

function toggleFormat(fmt: PublicationFormatType): void {
  const idx = pubCfg.formats.indexOf(fmt)
  if (idx >= 0) {
    if (pubCfg.formats.length > 1) {
      pubCfg.formats.splice(idx, 1)
    }
  } else {
    pubCfg.formats.push(fmt)
  }
}

function downloadUrl(url: string): void {
  window.open(url, '_blank', 'noopener,noreferrer')
}

function downloadArchive(fmt: 'newick' | 'distance_csv' | 'report_json' | 'delivery_zip'): void {
  if (!store.currentJob) return
  downloadUrl(phyloApi.getExportUrl(store.currentJob.job_id, fmt))
}

async function handleRender(): Promise<void> {
  await store.renderPublicationWithCurrentStyle(true)
}
</script>

<template>
  <div class="export-panel">
    <!-- 继承单一样式源的实时摘要 -->
    <div class="inherit-card">
      <div class="inherit-head">
        <span>当前继承样式</span>
        <span v-if="store.isPublicationStale" class="stale-chip">样式已变动</span>
      </div>
      <div class="inherit-tags">
        <span>{{ themeLabels[store.visual.journalTheme] || store.visual.journalTheme }}</span>
        <span>{{ fontLabels[store.visual.fontFamily] || store.visual.fontFamily }} · {{ store.visual.fontSize }}px</span>
        <span>{{ store.visual.useBranchLengths ? '含枝长' : '拓扑等长' }}</span>
        <span>{{ store.visual.showScaleBar ? '含标尺' : '无标尺' }}</span>
        <span>{{ labelFmtLabels[store.visual.labelFormat] || store.visual.labelFormat }}</span>
      </div>
    </div>

    <BioEmptyState
      v-if="!hasJob"
      title="当前暂无已保存的任务树"
      description="请先完成构树任务或从历史任务载入后再生成发表级图件。"
      :compact="true"
      icon="inbox"
    />

    <template v-else>
      <section class="cfg-card">
        <div class="form-row">
          <div class="form-group">
            <label class="form-label">版式布局</label>
            <select v-model="pubCfg.layout" class="neo-select">
              <option value="circular">环形多环</option>
              <option value="half_circular">半圆宽幅</option>
              <option value="rectangular">矩形多轨</option>
              <option value="composite">复合双拼 (环+特写)</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">期刊栏宽</label>
            <select v-model="pubCfg.journal_width" class="neo-select">
              <option value="auto">自适应</option>
              <option value="single_col">单栏 (89 mm)</option>
              <option value="double_col">双栏 (183 mm)</option>
            </select>
          </div>
        </div>

        <div class="form-row">
          <div class="form-group">
            <label class="form-label">支持率呈现</label>
            <select v-model="pubCfg.support_style" class="neo-select">
              <option value="dots">分级圆点</option>
              <option value="text">数值文本</option>
              <option value="both">圆点 + 数值</option>
              <option value="none">不显示</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">分辨率</label>
            <select v-model.number="pubCfg.dpi" class="neo-select">
              <option :value="300">300 DPI</option>
              <option :value="600">600 DPI</option>
            </select>
          </div>
        </div>

        <div class="form-row">
          <div class="form-group">
            <label class="form-label">标签密度</label>
            <select v-model="pubCfg.label_density" class="neo-select">
              <option value="auto">自动</option>
              <option value="all">全部显示</option>
              <option value="smart_query">仅突出查询株</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">支系着色范围</label>
            <select v-model="pubCfg.clade_shading_mode" class="neo-select">
              <option value="query_clade">目标支系</option>
              <option value="all_clades">全部单系</option>
              <option value="none">不着色</option>
            </select>
          </div>
        </div>

        <div class="form-group">
          <label class="form-label">输出格式</label>
          <div class="fmt-row">
            <button
              v-for="fmt in (['pdf', 'svg', 'png'] as const)"
              :key="fmt"
              type="button"
              class="fmt-chip"
              :class="{ active: pubCfg.formats.includes(fmt) }"
              @click="toggleFormat(fmt)"
            >
              {{ fmt.toUpperCase() }}
            </button>
          </div>
        </div>

        <div class="chk-grid">
          <label class="chk-item">
            <input v-model="pubCfg.show_genus_strip" type="checkbox" />
            <span>分类环/列</span>
          </label>
          <label class="chk-item">
            <input v-model="pubCfg.show_host_strip" type="checkbox" />
            <span>宿主环/列</span>
          </label>
          <label class="chk-item">
            <input v-model="pubCfg.show_genome_length" type="checkbox" />
            <span>基因组长度</span>
          </label>
          <label class="chk-item">
            <input v-model="pubCfg.show_gc_bar" type="checkbox" />
            <span>GC 含量</span>
          </label>
          <label class="chk-item">
            <input v-model="pubCfg.show_query_star" type="checkbox" />
            <span>查询星标</span>
          </label>
          <label class="chk-item">
            <input v-model="pubCfg.ladderize" type="checkbox" />
            <span>阶梯整理</span>
          </label>
        </div>

        <div class="form-group">
          <label class="form-label">图件标题（可选）</label>
          <input
            v-model="pubCfg.title"
            class="neo-input"
            placeholder="留空则不输出顶部标题"
          />
        </div>

        <button
          type="button"
          class="btn-render"
          :disabled="store.isRenderingPublication"
          data-testid="pub-generate-btn"
          @click="handleRender"
        >
          {{
            store.isRenderingPublication
              ? '正在渲染高清图件...'
              : store.isPublicationStale
                ? '按新样式重新渲染'
                : '按当前样式生成发表图件'
          }}
        </button>
      </section>

      <!-- 已生成图件清单 -->
      <section v-if="layoutGroups.length > 0" class="result-card">
        <div class="res-head">已生成图件（{{ layoutGroups.length }} 组版式）</div>
        <div v-for="grp in layoutGroups" :key="grp.layout" class="grp-row">
          <div class="grp-info">
            <span class="grp-label">{{ grp.label }}</span>
            <button
              v-if="grp.preferredPreview"
              type="button"
              class="btn-preview"
              @click="store.openFigurePreview(grp.preferredPreview.filename)"
            >
              预览
            </button>
          </div>
          <div class="grp-dl">
            <button
              v-for="item in grp.formats"
              :key="item.filename"
              type="button"
              class="btn-dl"
              :title="`${item.filename} (${formatFileSize(item.size_bytes)})`"
              @click="downloadUrl(phyloApi.getFigureUrl(store.currentJob!.job_id, item.filename))"
            >
              {{ item.format.toUpperCase() }}
            </button>
          </div>
        </div>
      </section>

      <!-- 低频维护与外部平台折叠收纳 -->
      <details class="adv-section">
        <summary class="adv-summary">原始数据归档下载</summary>
        <div class="adv-body">
          <p class="adv-note">
            导出建树原始文件、距离矩阵与完整任务报告，用于存档或二次分析。
          </p>
          <div class="archive-grid">
            <button type="button" class="btn-sub" @click="downloadArchive('newick')">
              Newick 树
            </button>
            <button type="button" class="btn-sub" @click="downloadArchive('distance_csv')">
              距离矩阵 CSV
            </button>
            <button type="button" class="btn-sub" @click="downloadArchive('report_json')">
              报告 JSON
            </button>
            <button
              v-if="store.currentJob?.qc_report"
              type="button"
              class="btn-sub"
              @click="downloadArchive('delivery_zip')"
            >
              完整交付 ZIP
            </button>
          </div>
        </div>
      </details>

      <ItolIntegrationSection />
    </template>
  </div>
</template>

<style scoped>
.export-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.inherit-card {
  background: #f0fdfa;
  border: 1px solid #99f6e4;
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.inherit-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11px;
  font-weight: 700;
  color: #0f766e;
}

.stale-chip {
  font-size: 10px;
  color: #1d4ed8;
  background: #dbeafe;
  padding: 1px 6px;
  border-radius: 999px;
}

.inherit-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.inherit-tags span {
  font-size: 10px;
  color: #115e59;
  background: #ffffff;
  border: 1px solid #ccfbf1;
  padding: 2px 6px;
  border-radius: 4px;
}

.empty-box {
  text-align: center;
  padding: 18px 12px;
  font-size: 12px;
  color: #64748b;
  background: #f8fafc;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  line-height: 1.5;
}

.cfg-card,
.result-card {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.form-label {
  font-size: 11px;
  font-weight: 600;
  color: #475569;
}

.neo-select,
.neo-input {
  width: 100%;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #0f172a;
  font-size: 12px;
  padding: 5px 7px;
  box-sizing: border-box;
}

.fmt-row {
  display: flex;
  gap: 6px;
}

.fmt-chip {
  flex: 1;
  padding: 5px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #475569;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}

.fmt-chip.active {
  border-color: #0f766e;
  background: #0f766e;
  color: #ffffff;
}

.chk-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px 8px;
}

.chk-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  color: #334155;
  cursor: pointer;
}

.btn-render {
  width: 100%;
  padding: 8px 12px;
  border: none;
  border-radius: 7px;
  background: #2563eb;
  color: #ffffff;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.btn-render:hover:not(:disabled) {
  background: #1d4ed8;
}

.btn-render:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.res-head {
  font-size: 11px;
  font-weight: 700;
  color: #0f172a;
}

.grp-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 7px 8px;
}

.grp-info {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.grp-label {
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
}

.grp-dl {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}

.btn-preview,
.btn-dl {
  padding: 3px 8px;
  border-radius: 5px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.btn-preview {
  border: 1px solid #99f6e4;
  background: #f0fdfa;
  color: #0f766e;
}

.btn-dl {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
}

.btn-dl:hover {
  border-color: #2563eb;
  color: #2563eb;
}

.adv-section {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.adv-summary {
  padding: 8px 10px;
  font-size: 12px;
  font-weight: 600;
  color: #334155;
  cursor: pointer;
  user-select: none;
}

.adv-body {
  padding: 0 10px 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.adv-note {
  margin: 0;
  font-size: 11px;
  color: #64748b;
  line-height: 1.45;
}

.archive-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}

.btn-sub {
  padding: 6px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.btn-sub:hover {
  border-color: #2563eb;
  color: #1d4ed8;
}
</style>
