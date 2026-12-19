<script setup lang="ts">
import { computed } from 'vue'
import { useAppStore } from '../../../stores/app'
import { phyloApi } from '../api/phyloApi'
import { usePhyloStore } from '../stores/usePhyloStore'

const emit = defineEmits<{
  (e: 'back-to-refs'): void
}>()

const appStore = useAppStore()
const store = usePhyloStore()

const qc = computed(() => store.currentJob?.qc_report || null)

const STATUS_LABEL: Record<string, string> = {
  pass: '通过',
  warn: '警告',
  fail: '未通过',
}

function statusText(status: string): string {
  return STATUS_LABEL[status] || status
}

async function copyText(txt: string, label: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(txt)
    appStore.showNotification(`已复制${label}`, 'success')
  } catch {
    appStore.showNotification('复制失败，请手动选中文本复制', 'warning')
  }
}

function downloadDeliveryZip(): void {
  if (!store.currentJob) return
  window.open(
    phyloApi.getExportUrl(store.currentJob.job_id, 'delivery_zip'),
    '_blank',
    'noopener,noreferrer'
  )
}
</script>

<template>
  <div class="qc-panel">
    <div v-if="!qc" class="empty-box">
      当前进化树暂无噬菌体分类质检报告；请先运行「噬菌体分类」流程任务。
    </div>

    <template v-else>
      <div class="overall-banner" :class="`st-${qc.overall_status}`">
        <div>
          <div class="ov-title">综合质检结果：{{ statusText(qc.overall_status) }}</div>
          <div v-if="qc.best_model" class="ov-sub">
            最优模型：<strong>{{ qc.best_model }}</strong>
            <span v-if="qc.best_model_bic !== null"> · BIC {{ qc.best_model_bic }}</span>
          </div>
        </div>
        <button type="button" class="btn-zip" @click="downloadDeliveryZip">打包交付 ZIP</button>
      </div>

      <div class="qc-list">
        <div v-for="chk in qc.checks" :key="chk.key" class="qc-card">
          <div class="qc-head">
            <span class="qc-title">{{ chk.title }}</span>
            <span class="qc-badge" :class="`badge-${chk.status}`">{{ statusText(chk.status) }}</span>
          </div>
          <div class="qc-obs">{{ chk.observed }}</div>
          <div class="qc-exp">{{ chk.explanation }}</div>
        </div>
      </div>

      <button
        v-if="!qc.ani_tree_consistent || qc.overall_status !== 'pass'"
        type="button"
        class="btn-recheck"
        @click="emit('back-to-refs')"
      >
        返回调整参考集与外群（复用已有比对缓存）
      </button>

      <div class="statement-box">
        <div class="st-head">
          <span>分类结论草稿（中文）</span>
          <button type="button" class="btn-mini" @click="copyText(qc.conclusion_zh, '中文结论')">
            复制
          </button>
        </div>
        <div class="st-text">{{ qc.conclusion_zh }}</div>

        <div class="st-head" style="margin-top: 8px">
          <span>Manuscript Statement (English)</span>
          <button type="button" class="btn-mini" @click="copyText(qc.conclusion_en, '英文结论')">
            复制
          </button>
        </div>
        <div class="st-text">{{ qc.conclusion_en }}</div>
      </div>

      <details v-if="qc.iqtree_command" class="tech-details">
        <summary class="tech-summary">构树命令行参数</summary>
        <div class="tech-body">{{ qc.iqtree_command }}</div>
      </details>
    </template>
  </div>
</template>

<style scoped>
.qc-panel { display: flex; flex-direction: column; gap: 10px; }
.empty-box { text-align: center; padding: 20px 12px; font-size: 12px; color: #64748b; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 8px; line-height: 1.5; }
.overall-banner { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 10px; border-radius: 8px; border: 1px solid; }
.st-pass { background: #f0fdf4; border-color: #bbf7d0; color: #14532d; }
.st-warn { background: #fffbeb; border-color: #fde68a; color: #78350f; }
.st-fail { background: #fef2f2; border-color: #fecaca; color: #7f1d1d; }
.ov-title { font-size: 12px; font-weight: 700; }
.ov-sub { font-size: 11px; margin-top: 2px; }
.btn-zip { border: none; border-radius: 6px; background: #2563eb; color: #fff; font-size: 11px; font-weight: 700; padding: 6px 10px; cursor: pointer; white-space: nowrap; }
.qc-list { display: flex; flex-direction: column; gap: 6px; }
.qc-card { background: #fff; border: 1px solid #e2e8f0; border-radius: 7px; padding: 8px 10px; display: flex; flex-direction: column; gap: 3px; }
.qc-head { display: flex; justify-content: space-between; align-items: center; gap: 6px; }
.qc-title { font-size: 12px; font-weight: 700; color: #0f172a; }
.qc-badge { font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 999px; white-space: nowrap; }
.badge-pass { background: #dcfce7; color: #166534; }
.badge-warn { background: #fef3c7; color: #92400e; }
.badge-fail { background: #fee2e2; color: #991b1b; }
.qc-obs { font-size: 11px; font-weight: 600; color: #334155; }
.qc-exp { font-size: 11px; color: #64748b; line-height: 1.4; }
.btn-recheck { width: 100%; padding: 7px; border: 1px solid #f59e0b; border-radius: 6px; background: #fffbeb; color: #b45309; font-size: 11px; font-weight: 700; cursor: pointer; }
.statement-box { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 9px; display: flex; flex-direction: column; gap: 4px; }
.st-head { display: flex; justify-content: space-between; align-items: center; font-size: 11px; font-weight: 700; color: #334155; }
.btn-mini { border: 1px solid #cbd5e1; background: #fff; border-radius: 4px; font-size: 10px; padding: 2px 7px; cursor: pointer; color: #2563eb; }
.st-text { font-size: 11px; color: #1e293b; line-height: 1.5; background: #fff; border: 1px solid #e2e8f0; border-radius: 5px; padding: 7px; user-select: text; }
.tech-details { border: 1px solid #e2e8f0; border-radius: 8px; background: #f8fafc; }
.tech-summary { padding: 7px 10px; font-size: 11px; font-weight: 600; color: #475569; cursor: pointer; }
.tech-body { padding: 0 10px 10px; font-size: 10px; font-family: monospace; color: #334155; word-break: break-all; line-height: 1.5; }
</style>
