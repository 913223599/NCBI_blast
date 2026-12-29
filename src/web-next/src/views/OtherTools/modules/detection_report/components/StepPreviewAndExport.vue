<script setup lang="ts">
import { ref, watch } from 'vue'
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
  <div v-if="snapshot.project && snapshot.stats" class="dr-panel">
    <h4>报告导出与 11 项审核确认稿门禁</h4>

    <div v-if="snapshot.release_errors.length === 0" class="dr-banner ok">
      已全部通过审核确认稿门禁，可导出正式确认稿。
    </div>
    <div v-else class="dr-banner warn">
      <div style="font-weight: 600; margin-bottom: 6px">
        尚有 {{ snapshot.release_errors.length }} 项未满足签发条件（仍可导出草稿供内部复核）：
      </div>
      <ul style="margin: 0; padding-left: 18px">
        <li v-for="(err, idx) in snapshot.release_errors" :key="idx" class="gate-error-item">
          {{ err }}
        </li>
      </ul>
    </div>

    <div class="dr-bar-left" style="flex-wrap: wrap">
      <button type="button" class="dr-btn" :disabled="busy" @click="doExport('docx', false)">导出 Word 草稿</button>
      <button type="button" class="dr-btn" :disabled="busy" @click="doExport('html', false)">导出 HTML 草稿</button>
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
      <button type="button" class="dr-btn" :disabled="busy" @click="doExport('csv', false)">导出标注 CSV</button>
      <button type="button" class="dr-btn" :disabled="busy" @click="doExport('json', false)">导出项目 JSON</button>
    </div>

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
      <button type="button" class="dr-btn" @click="emit('refresh-preview')">刷新预览</button>
      <button type="button" class="dr-btn primary" :disabled="busy" @click="submitSummary">保存摘要覆盖</button>
    </div>

    <iframe v-if="previewUrl" :src="previewUrl" class="dr-preview-frame" title="检测报告 HTML 预览" />
  </div>
</template>
