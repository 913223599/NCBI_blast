<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { BioAlertBanner, BioEmptyState } from '../../../../../components/ui'
import { downloadFileFromUrl } from '../../../../../utils/fileDownloader'
import { exportDownloadUrl } from '../detectionReportApi'
import type { DetectionReportSnapshot } from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  busy: boolean
  previewUrl: string
}>()

const emit = defineEmits<{
  (e: 'save-summary', manual: Record<string, unknown>): void
  (e: 'refresh-preview'): void
}>()

const headline = ref(props.snapshot.project?.summary_manual?.headline || '')
const action = ref(props.snapshot.project?.summary_manual?.action || '')
const interpretation = ref(props.snapshot.project?.summary_manual?.interpretation || '')
const previewHtml = ref('')
const previewLoading = ref(false)
const previewError = ref('')
let previewSeq = 0

const hasCustomSummary = computed(() =>
  Boolean(headline.value.trim() || action.value.trim() || interpretation.value.trim())
)

async function loadPreview(): Promise<void> {
  const url = props.previewUrl
  if (!url) {
    previewHtml.value = ''
    previewError.value = ''
    previewLoading.value = false
    return
  }
  const seq = ++previewSeq
  previewLoading.value = true
  previewError.value = ''
  try {
    const resp = await fetch(url, { cache: 'no-store' })
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`
      try {
        const data = (await resp.json()) as Record<string, unknown>
        if (data.detail) detail = String(data.detail)
      } catch {
        const text = await resp.text().catch(() => '')
        if (text) detail = text.slice(0, 200)
      }
      throw new Error(detail)
    }
    const htmlDoc = await resp.text()
    if (seq === previewSeq) {
      previewHtml.value = htmlDoc
    }
  } catch (err) {
    if (seq === previewSeq) {
      previewHtml.value = ''
      previewError.value = err instanceof Error ? err.message : String(err)
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

function handleRefreshPreview(): void {
  emit('refresh-preview')
  void loadPreview()
}

watch(
  () => [props.previewUrl, props.snapshot.project?.modified] as const,
  () => {
    void loadPreview()
  },
  { immediate: true }
)

watch(
  () => [props.snapshot.project?.project_id, props.snapshot.project?.summary_manual] as const,
  () => {
    headline.value = props.snapshot.project?.summary_manual?.headline || ''
    action.value = props.snapshot.project?.summary_manual?.action || ''
    interpretation.value = props.snapshot.project?.summary_manual?.interpretation || ''
  },
  { deep: true }
)

async function doExport(fmt: 'docx' | 'html' | 'csv' | 'json', final: boolean): Promise<void> {
  const pid = props.snapshot.project?.project_id
  if (!pid) return
  const title = props.snapshot.project?.meta.title || pid.slice(-8)
  const suffix = final ? '确认稿' : '草稿'
  const ext = fmt
  const filename = fmt === 'csv' ? `${title}_标注明细.csv` : fmt === 'json' ? `${title}_项目备份.json` : `${title}_${suffix}.${ext}`
  await downloadFileFromUrl(exportDownloadUrl(pid, fmt, final), filename)
}

function submitSummary(): void {
  emit('save-summary', {
    ...(props.snapshot.project?.summary_manual || {}),
    headline: headline.value.trim(),
    action: action.value.trim(),
    interpretation: interpretation.value.trim(),
  })
}
</script>

<template>
  <div v-if="snapshot.project && snapshot.stats" class="dr-root">
    <section class="dr-panel" aria-labelledby="dr-export-heading">
      <div class="dr-section-head">
        <div>
          <h4 id="dr-export-heading">报告导出与 11 项审核确认稿门禁</h4>
          <p class="dr-section-sub">全部门禁通过后可签发正式确认稿；草稿、标注 CSV 与项目备份可随时导出。</p>
        </div>
        <button type="button" class="dr-btn sm" :disabled="previewLoading" @click="handleRefreshPreview">
          {{ previewLoading ? '正在刷新...' : '刷新预览' }}
        </button>
      </div>

      <BioAlertBanner v-if="snapshot.release_errors.length === 0" tone="success" compact>
        已全部通过审核确认稿门禁，可导出正式确认稿。
      </BioAlertBanner>
      <BioAlertBanner v-else tone="warning" compact>
        <div style="font-weight: 600">
          尚有 {{ snapshot.release_errors.length }} 项未满足签发条件（仍可导出草稿供内部复核）：
        </div>
        <ul class="dr-gate-list">
          <li v-for="(err, idx) in snapshot.release_errors" :key="idx" class="gate-error-item">
            {{ err }}
          </li>
        </ul>
      </BioAlertBanner>

      <div class="dr-export-bar">
        <div class="dr-export-group">
          <span class="dr-export-label">草稿与备份</span>
          <button type="button" class="dr-btn" :disabled="busy" @click="doExport('docx', false)">导出 Word 草稿</button>
          <button type="button" class="dr-btn" :disabled="busy" @click="doExport('html', false)">导出 HTML 草稿</button>
          <button type="button" class="dr-btn" :disabled="busy" @click="doExport('csv', false)">导出标注 CSV</button>
          <button type="button" class="dr-btn" :disabled="busy" @click="doExport('json', false)">导出项目 JSON</button>
        </div>
        <div class="dr-export-group">
          <span class="dr-export-label">正式确认稿</span>
          <button
            type="button"
            class="dr-btn primary"
            data-testid="export-final-docx-btn"
            :disabled="busy || snapshot.release_errors.length > 0"
            @click="doExport('docx', true)"
          >
            导出 Word 确认稿
          </button>
          <button
            type="button"
            class="dr-btn primary"
            :disabled="busy || snapshot.release_errors.length > 0"
            @click="doExport('html', true)"
          >
            导出 HTML 确认稿
          </button>
        </div>
      </div>

      <details class="dr-collapsible" :open="hasCustomSummary">
        <summary>
          <span>自定义摘要覆盖（可选，留空自动归纳）</span>
          <span class="dr-chip">{{ hasCustomSummary ? '已自定义' : '使用自动归纳' }}</span>
        </summary>
        <div class="dr-collapsible-body">
          <div class="dr-grid-2">
            <div class="dr-field">
              <label for="dr-sum-headline">自定义关注重点（留空用自动归纳）</label>
              <input id="dr-sum-headline" v-model="headline" type="text" class="dr-input" />
            </div>
            <div class="dr-field">
              <label for="dr-sum-action">自定义后续建议（留空用自动归纳）</label>
              <input id="dr-sum-action" v-model="action" type="text" class="dr-input" />
            </div>
          </div>
          <div class="dr-field">
            <label for="dr-sum-interp">自定义结果解释（留空用自动归纳）</label>
            <textarea id="dr-sum-interp" v-model="interpretation" class="dr-textarea" />
          </div>
          <div class="dr-bar-right" style="justify-content: flex-end">
            <button type="button" class="dr-btn primary" :disabled="busy" @click="submitSummary">保存摘要覆盖</button>
          </div>
        </div>
      </details>

      <BioAlertBanner
        v-if="previewError"
        tone="error"
        :message="`报告预览加载失败：${previewError}`"
        data-testid="preview-error-banner"
      >
        <template #actions>
          <button type="button" class="dr-btn sm" @click="loadPreview">重试</button>
        </template>
      </BioAlertBanner>
      <BioEmptyState
        v-else-if="previewLoading && !previewHtml"
        title="正在生成报告预览..."
        :compact="true"
        icon="loader"
      />
      <iframe
        v-if="previewHtml"
        :srcdoc="previewHtml"
        sandbox="allow-same-origin"
        class="dr-preview-frame"
        data-testid="report-preview-iframe"
        title="检测报告 HTML 预览"
      />
    </section>
  </div>
</template>
