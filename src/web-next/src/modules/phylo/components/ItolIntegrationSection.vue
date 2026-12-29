<script setup lang="ts">
import { computed, ref } from 'vue'
import { BioEmptyState } from '../../../components/ui'
import { useAppStore } from '../../../stores/app'
import { phyloApi } from '../api/phyloApi'
import { formatFileSize } from '../core/FigurePreviewHelper'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { ItolDisplayModeType, ItolExportFormatType } from '../types/phylo'

const appStore = useAppStore()
const store = usePhyloStore()

const itolTreeInput = ref('')
const itolFormat = ref<ItolExportFormatType>('pdf')
const itolDisplayMode = ref<ItolDisplayModeType>('circular')
const itolBootstrap = ref(true)
const itolIgnoreLength = ref(false)
const itolDatasetsVisible = ref('')
const itolDpi = ref(300)
const isPullingItol = ref(false)

const hasJob = computed(() => Boolean(store.currentJob?.newick))
const itolExports = computed(() => store.availableItolExports)
const itolTemplateFiles = computed(() => store.currentJob?.qc_report?.itol_files ?? [])

function openUrl(url: string): void {
  window.open(url, '_blank', 'noopener,noreferrer')
}

function downloadItolBundle(): void {
  if (!store.currentJob) return
  openUrl(phyloApi.getItolUploadBundleUrl(store.currentJob.job_id, store.visual.labelFormat))
}

function downloadItolAsciiNewick(): void {
  if (!store.currentJob) return
  openUrl(phyloApi.getItolNewickUrl(store.currentJob.job_id))
}

function downloadItolTemplate(filename: string): void {
  if (!store.currentJob) return
  openUrl(phyloApi.getItolFileUrl(store.currentJob.job_id, filename))
}

async function copyItolAsciiNewick(): Promise<void> {
  if (!store.currentJob) return
  try {
    const txt = await phyloApi.fetchItolNewickText(store.currentJob.job_id)
    await navigator.clipboard.writeText(txt)
    appStore.showNotification('已复制 iTOL 纯 ASCII Newick', 'success')
  } catch (e: unknown) {
    appStore.showNotification(e instanceof Error ? e.message : '复制失败', 'warning')
  }
}

async function handlePullItol(): Promise<void> {
  if (!store.currentJob) return
  const raw = itolTreeInput.value.trim()
  if (!raw) {
    appStore.showNotification('请先填入 iTOL Tree ID 或完整链接', 'warning')
    return
  }
  isPullingItol.value = true
  try {
    const res = await phyloApi.pullItolFigure(store.currentJob.job_id, {
      tree_id_or_url: raw,
      format: itolFormat.value,
      display_mode: itolDisplayMode.value,
      bootstrap_display: itolBootstrap.value,
      ignore_branch_length: itolIgnoreLength.value,
      datasets_visible: itolDatasetsVisible.value.trim(),
      dpi: itolDpi.value,
    })
    const latest = await phyloApi.getJob(store.currentJob.job_id)
    store.currentJob = latest
    store.openFigurePreview(res.filename, true)
    appStore.showNotification(`已从 iTOL 拉取 ${res.filename}`, 'success')
  } catch (e: unknown) {
    appStore.showNotification(`拉取 iTOL 失败: ${e instanceof Error ? e.message : String(e)}`, 'error')
  } finally {
    isPullingItol.value = false
  }
}
</script>

<template>
  <details class="adv-section">
    <summary class="adv-summary">iTOL 外部平台联动（低频高级）</summary>
    <div class="adv-body">
      <p class="adv-note">
        需在 iTOL 官网手工精修样式时使用；日常出图优先使用上方本地高清出图。
      </p>

      <BioEmptyState v-if="!hasJob" title="暂无可用任务树" :compact="true" icon="inbox" />
      <template v-else>
        <div class="btn-row">
          <button type="button" class="btn-sub" @click="downloadItolBundle">下载上传 ZIP 包</button>
          <button type="button" class="btn-sub" @click="downloadItolAsciiNewick">ASCII 树文件</button>
          <button type="button" class="btn-sub" @click="copyItolAsciiNewick">复制 ASCII 树</button>
          <button
            type="button"
            class="btn-sub"
            @click="openUrl('https://itol.embl.de/upload.cgi')"
          >
            打开 iTOL 上传页
          </button>
        </div>

        <div v-if="itolTemplateFiles.length > 0" class="tpl-group">
          <div class="sub-label">注释模板（可拖入 iTOL）：</div>
          <div class="tpl-grid">
            <button
              v-for="fname in itolTemplateFiles"
              :key="fname"
              type="button"
              class="btn-tpl"
              :title="fname"
              @click="downloadItolTemplate(fname)"
            >
              {{ fname }}
            </button>
          </div>
        </div>

        <div class="pull-form">
          <div class="sub-label">从 iTOL 链接回传图件：</div>
          <input
            v-model="itolTreeInput"
            class="neo-input"
            placeholder="https://itol.embl.de/tree/... 或 Tree ID"
          />
          <div class="row-2">
            <select v-model="itolDisplayMode" class="neo-select">
              <option value="circular">环形</option>
              <option value="rectangular">矩形</option>
              <option value="unrooted">无根</option>
            </select>
            <select v-model="itolFormat" class="neo-select">
              <option value="pdf">PDF</option>
              <option value="svg">SVG</option>
              <option value="png">PNG</option>
              <option value="eps">EPS</option>
            </select>
          </div>
          <div class="chk-row">
            <label><input v-model="itolBootstrap" type="checkbox" /> 显示支持率</label>
            <label><input v-model="itolIgnoreLength" type="checkbox" /> 忽略枝长</label>
          </div>
          <button
            type="button"
            class="btn-pull"
            :disabled="isPullingItol"
            @click="handlePullItol"
          >
            {{ isPullingItol ? '正在拉取...' : '拉取 iTOL 导出图件' }}
          </button>
        </div>

        <div v-if="itolExports.length > 0" class="export-list">
          <div v-for="item in itolExports" :key="item.filename" class="export-item">
            <span class="exp-name" :title="item.filename">{{ item.filename }}</span>
            <span class="exp-meta">{{ formatFileSize(item.size_bytes) }}</span>
            <button type="button" class="btn-mini" @click="store.openFigurePreview(item.filename)">
              预览
            </button>
            <button
              type="button"
              class="btn-mini"
              @click="openUrl(phyloApi.getFigureUrl(store.currentJob!.job_id, item.filename))"
            >
              下载
            </button>
          </div>
        </div>
      </template>
    </div>
  </details>
</template>

<style scoped>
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
.empty-hint {
  font-size: 11px;
  color: #94a3b8;
}
.btn-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.btn-sub,
.btn-tpl {
  padding: 5px 7px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  color: #334155;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.btn-sub:hover,
.btn-tpl:hover {
  border-color: #2563eb;
  color: #1d4ed8;
}
.tpl-group,
.pull-form {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.sub-label {
  font-size: 11px;
  font-weight: 600;
  color: #475569;
}
.tpl-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px;
}
.btn-tpl {
  font-family: monospace;
  font-size: 10px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: left;
}
.row-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.neo-input,
.neo-select {
  width: 100%;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 5px 7px;
  font-size: 11px;
  background: #ffffff;
  box-sizing: border-box;
}
.chk-row {
  display: flex;
  gap: 12px;
  font-size: 11px;
  color: #334155;
}
.btn-pull {
  padding: 6px 10px;
  border: none;
  border-radius: 6px;
  background: #334155;
  color: #ffffff;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.btn-pull:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.export-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.export-item {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 4px 6px;
  border: 1px solid #e2e8f0;
  border-radius: 5px;
  background: #ffffff;
  font-size: 10px;
}
.exp-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: monospace;
  color: #1e293b;
}
.exp-meta {
  color: #64748b;
  white-space: nowrap;
}
.btn-mini {
  padding: 2px 6px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  background: #f8fafc;
  color: #2563eb;
  font-size: 10px;
  cursor: pointer;
}
</style>
