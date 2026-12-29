<script setup lang="ts">
import { ref } from 'vue'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { safeCloseDialog, safeShowModal } from '../../../../../utils/dialogHelper'
import type {
  DetectionReportConfig,
  ReportProject,
  ReportProjectListItem,
} from '../detectionReportTypes'

const props = defineProps<{
  projects: ReportProjectListItem[]
  currentProject: ReportProject | null
  config: DetectionReportConfig
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'select', projectId: string): void
  (e: 'demo'): void
  (e: 'refresh'): void
  (e: 'delete', projectId: string, suffix: string): void
  (e: 'save-config', patch: Partial<DetectionReportConfig>): void
}>()

const settingsDialogRef = ref<HTMLDialogElement | null>(null)
const deleteDialogRef = ref<HTMLDialogElement | null>(null)

const cfgForm = ref<DetectionReportConfig>({ ...props.config })
const deleteSuffix = ref('')

function openSettings(): void {
  cfgForm.value = { ...props.config }
  if (settingsDialogRef.value) safeShowModal(settingsDialogRef.value)
}

function submitSettings(): void {
  emit('save-config', {
    org_header: cfgForm.value.org_header,
    footer_copyright: cfgForm.value.footer_copyright,
    default_method: cfgForm.value.default_method,
    default_database: cfgForm.value.default_database,
    llm_model: cfgForm.value.llm_model,
    llm_base_url: cfgForm.value.llm_base_url,
  })
  if (settingsDialogRef.value) safeCloseDialog(settingsDialogRef.value)
}

function openDelete(): void {
  deleteSuffix.value = ''
  if (deleteDialogRef.value) safeShowModal(deleteDialogRef.value)
}

function submitDelete(): void {
  if (!props.currentProject || !deleteSuffix.value.trim()) return
  emit('delete', props.currentProject.project_id, deleteSuffix.value.trim())
  if (deleteDialogRef.value) safeCloseDialog(deleteDialogRef.value)
}

function onSelectChange(ev: Event): void {
  const val = (ev.target as HTMLSelectElement).value
  if (val) emit('select', val)
}

function handleEnter(ev: KeyboardEvent, action: () => void): void {
  if (shouldSubmitOnEnter(ev)) {
    ev.preventDefault()
    action()
  }
}
</script>

<template>
  <div class="dr-project-bar">
    <div class="dr-bar-left">
      <select
        class="dr-select"
        :value="currentProject?.project_id || ''"
        :disabled="busy || projects.length === 0"
        aria-label="选择检测报告项目"
        @change="onSelectChange"
      >
        <option v-if="projects.length === 0" value="">暂无项目，请导入表格或载入示例</option>
        <option v-for="item in projects" :key="item.id" :value="item.id">
          {{ item.title }} ({{ item.rows }} 条)
        </option>
      </select>
      <button type="button" class="dr-btn" :disabled="busy" @click="emit('demo')">载入示例</button>
      <button type="button" class="dr-btn" :disabled="busy" @click="emit('refresh')">刷新</button>
      <button
        v-if="currentProject"
        type="button"
        class="dr-btn danger-outline"
        :disabled="busy"
        @click="openDelete"
      >
        删除项目
      </button>
    </div>

    <div class="dr-bar-right">
      <button type="button" class="dr-btn" :disabled="busy" @click="openSettings">报告抬头与设置</button>
    </div>

    <dialog ref="settingsDialogRef" class="dr-dialog" closedby="any" aria-labelledby="dr-settings-title">
      <div class="dr-dialog-header">
        <h4 id="dr-settings-title">报告抬头与默认配置</h4>
      </div>
      <div class="dr-dialog-body">
        <div class="dr-grid-2">
          <div class="dr-field">
            <label for="dr-cfg-header">页眉机构名称</label>
            <input id="dr-cfg-header" v-model="cfgForm.org_header" type="text" class="dr-input" />
          </div>
          <div class="dr-field">
            <label for="dr-cfg-footer">页脚版权声明</label>
            <input id="dr-cfg-footer" v-model="cfgForm.footer_copyright" type="text" class="dr-input" />
          </div>
          <div class="dr-field">
            <label for="dr-cfg-method">默认检测方法</label>
            <input id="dr-cfg-method" v-model="cfgForm.default_method" type="text" class="dr-input" />
          </div>
          <div class="dr-field">
            <label for="dr-cfg-db">默认比对数据库</label>
            <input id="dr-cfg-db" v-model="cfgForm.default_database" type="text" class="dr-input" />
          </div>
          <div class="dr-field">
            <label for="dr-cfg-model">LLM 模型名（可选）</label>
            <input id="dr-cfg-model" v-model="cfgForm.llm_model" type="text" class="dr-input" placeholder="留空则沿用系统设置" />
          </div>
          <div class="dr-field">
            <label for="dr-cfg-base">LLM Base URL（可选）</label>
            <input id="dr-cfg-base" v-model="cfgForm.llm_base_url" type="text" class="dr-input" placeholder="留空则沿用系统设置" />
          </div>
        </div>
      </div>
      <div class="dr-dialog-footer">
        <button type="button" class="dr-btn" @click="settingsDialogRef && safeCloseDialog(settingsDialogRef)">取消</button>
        <button type="button" class="dr-btn primary" @click="submitSettings">保存设置</button>
      </div>
    </dialog>

    <dialog ref="deleteDialogRef" class="dr-dialog" closedby="any" aria-labelledby="dr-delete-title">
      <div class="dr-dialog-header">
        <h4 id="dr-delete-title">确认彻底删除当前项目</h4>
      </div>
      <div class="dr-dialog-body">
        <p v-if="currentProject" style="font-size: 13px; color: #475569; margin: 0 0 12px; line-height: 1.55">
          项目「{{ currentProject.meta.title }}」编号末 6 位为
          <strong>{{ currentProject.project_id.slice(-6) }}</strong>。请输入该 6 位字符确认删除：
        </p>
        <input
          v-model="deleteSuffix"
          type="text"
          class="dr-input"
          placeholder="输入项目编号末 6 位"
          autocorrect="off"
          autocapitalize="none"
          spellcheck="false"
          @keydown="handleEnter($event, submitDelete)"
        />
      </div>
      <div class="dr-dialog-footer">
        <button type="button" class="dr-btn" @click="deleteDialogRef && safeCloseDialog(deleteDialogRef)">取消</button>
        <button
          type="button"
          class="dr-btn danger"
          :disabled="!currentProject || deleteSuffix.trim().toLowerCase() !== currentProject.project_id.slice(-6).toLowerCase()"
          @click="submitDelete"
        >
          确认删除
        </button>
      </div>
    </dialog>
  </div>
</template>
