<script setup lang="ts">
/**
 * UnifiedBioInput - 统一生物序列输入组件
 * 整合：
 * 1. 本地文件拖拽 / Electron 原生对话框 / 浏览器 HTTP 上传
 * 2. FASTA / GenBank 文本粘贴与 450ms 防抖预检
 * 3. 基于 SearchableSampleSelect 的历史组装/注释产物搜索导入
 * 4. 内置 ContigSelector 多 Contig 筛选与单条序列摘要条
 */
import { onUnmounted, ref, watch } from 'vue'
import { useLocalFileTransfer } from '../../composables/useLocalFileTransfer'
import { useAppStore } from '../../stores/app'
import { createLogger } from '../../utils/logger'
import SearchableSampleSelect, { type SampleOption } from '../common/SearchableSampleSelect.vue'
import ContigSelector, { type BioContigMetaItem } from './ContigSelector.vue'

export type BioInputMode = 'upload' | 'paste' | 'assembly' | 'directory'

const logger = createLogger('UnifiedBioInput')

const props = withDefaults(
  defineProps<{
    mode?: BioInputMode
    fastaPath?: string
    fastaContent?: string
    selectedContigs?: string[]
    selectedTaskId?: string
    uploadLabel?: string
    pasteLabel?: string
    assemblyLabel?: string
    showDirectoryMode?: boolean
    directoryLabel?: string
    accept?: string
    electronFileType?: string | string[]
    uploadTip?: string
    uploadSubTip?: string
    pasteTip?: string
    pastePlaceholder?: string
    pasteRows?: number
    pasteDebounceMs?: number
    pasteMinLength?: number
    historyOptions?: SampleOption[]
    isHistoryLoading?: boolean
    historyLoadingText?: string
    historyEmptyText?: string
    historyLabel?: string
    historyPlaceholder?: string
    historyPathLabel?: string
    isInspecting?: boolean
    inspectLoadingText?: string
    inspectedContigs?: BioContigMetaItem[]
    inspectTotalLength?: number
    inspectGc?: number
    showContigSelector?: boolean
    showSingleContigBar?: boolean
    fallbackToTextOnUploadFail?: boolean
    uploadedDisplayName?: string
  }>(),
  {
    mode: 'upload',
    fastaPath: '',
    fastaContent: '',
    selectedContigs: () => [],
    selectedTaskId: '',
    uploadLabel: '本地文件上传',
    pasteLabel: '粘贴 FASTA 序列',
    assemblyLabel: '从组装历史选择',
    showDirectoryMode: false,
    directoryLabel: '导入目录 (含子目录)',
    accept: '.fasta,.fa,.fna,.fsa,.seq,.txt',
    electronFileType: 'fasta',
    uploadTip: '拖拽 FASTA 序列文件至此处，或点击选择文件',
    uploadSubTip: '支持 .fasta / .fa / .fna / .fsa 格式（基因组 Contigs 或 Scaffolds）',
    pasteTip: '请粘贴包含 > 头部或纯核酸的 FASTA 内容',
    pastePlaceholder: '>Sequence_1\nATGAAACGCATTAGCACCACCATTACCACCACCATCACCATT...',
    pasteRows: 6,
    pasteDebounceMs: 450,
    pasteMinLength: 1,
    historyOptions: () => [],
    isHistoryLoading: false,
    historyLoadingText: '正在拉取组装历史...',
    historyEmptyText: '暂未发现已完成的组装拼接任务，请使用文件上传或直接粘贴。',
    historyLabel: '选择组装任务产物:',
    historyPlaceholder: '-- 请选择组装任务 --',
    historyPathLabel: '产物路径:',
    isInspecting: false,
    inspectLoadingText: '正在解析序列 Contig 列表与长度分布...',
    inspectedContigs: () => [],
    inspectTotalLength: 0,
    inspectGc: 0,
    showContigSelector: true,
    showSingleContigBar: false,
    fallbackToTextOnUploadFail: false,
    uploadedDisplayName: '',
  }
)

const emit = defineEmits<{
  (e: 'update:mode', val: BioInputMode): void
  (e: 'update:fastaPath', val: string): void
  (e: 'update:fastaContent', val: string): void
  (e: 'update:selectedContigs', val: string[]): void
  (e: 'update:selectedTaskId', val: string): void
  (e: 'inspect', payload: { fasta_path?: string; fasta_content?: string }): void
  (e: 'file-resolved', payload: { path: string; fileName: string; stem: string }): void
  (e: 'history-selected', taskId: string, option?: SampleOption): void
  (e: 'uploading-change', uploading: boolean): void
}>()

const appStore = useAppStore()
const { openNativeFileDialog, resolveNativeFilePath, resolveSingleFilePath } = useLocalFileTransfer()
const fileInputRef = ref<HTMLInputElement | null>(null)
const isDragging = ref<boolean>(false)
const isUploading = ref<boolean>(false)
const internalFileName = ref<string>(props.uploadedDisplayName)

watch(
  () => props.uploadedDisplayName,
  (val) => {
    internalFileName.value = val
  }
)

watch(
  () => props.fastaPath,
  (val) => {
    if (!val) internalFileName.value = ''
  }
)

let pasteTimer: ReturnType<typeof setTimeout> | null = null

function clearPasteTimer(): void {
  if (pasteTimer) {
    clearTimeout(pasteTimer)
    pasteTimer = null
  }
}

onUnmounted(() => {
  clearPasteTimer()
})

function switchMode(nextMode: BioInputMode): void {
  emit('update:mode', nextMode)
}

function resolveStem(fileName: string): string {
  return fileName.replace(/\.(fasta|fa|fna|fsa|gbk|gb|genbank|seq|txt|gz)+$/gi, '')
}

function applyResolvedPath(filePath: string, explicitName?: string): void {
  const baseName = explicitName || filePath.split(/[/\\]/).pop() || filePath
  internalFileName.value = baseName
  emit('update:fastaPath', filePath)
  emit('update:fastaContent', '')
  emit('file-resolved', {
    path: filePath,
    fileName: baseName,
    stem: resolveStem(baseName),
  })
  emit('inspect', { fasta_path: filePath })
}

async function handleUploadClick(): Promise<void> {
  if (typeof window !== 'undefined' && window.electronAPI) {
    const paths = await openNativeFileDialog(props.electronFileType, false)
    if (paths && paths.length > 0 && paths[0]) {
      applyResolvedPath(paths[0])
    }
    return
  }
  fileInputRef.value?.click()
}

async function processFile(file: File): Promise<void> {
  const baseName = file.name
  internalFileName.value = baseName

  const localPath = resolveNativeFilePath(file)
  if (localPath) {
    applyResolvedPath(localPath, baseName)
    return
  }

  isUploading.value = true
  emit('uploading-change', true)
  try {
    const res = await resolveSingleFilePath(file)
    if (res.path) {
      applyResolvedPath(res.path, baseName)
    } else if (props.fallbackToTextOnUploadFail) {
      const text = await file.text()
      emit('update:mode', 'paste')
      emit('update:fastaPath', '')
      emit('update:fastaContent', text)
      emit('inspect', { fasta_content: text })
    } else {
      throw new Error(res.error || '服务器暂存文件失败')
    }
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err)
    logger.warn('文件上传失败:', msg)
    appStore.showNotification(`文件上传失败: ${msg}`, 'error')
    internalFileName.value = ''
    emit('update:fastaPath', '')
  } finally {
    isUploading.value = false
    emit('uploading-change', false)
  }
}

async function handleFileSelected(e: Event): Promise<void> {
  const input = e.target as HTMLInputElement | null
  const file = input?.files?.[0]
  if (!file || !input) return
  await processFile(file)
  input.value = ''
}

function handleFileDrop(e: DragEvent): void {
  isDragging.value = false
  const file = e.dataTransfer?.files?.[0]
  if (file) {
    void processFile(file)
  }
}

function handlePasteInput(e: Event): void {
  const val = (e.target as HTMLTextAreaElement).value
  emit('update:fastaContent', val)
  clearPasteTimer()
  pasteTimer = setTimeout(() => {
    if (val.trim().length >= props.pasteMinLength) {
      emit('inspect', { fasta_content: val })
    }
  }, props.pasteDebounceMs)
}

function clearPasteData(): void {
  clearPasteTimer()
  emit('update:fastaContent', '')
  emit('update:selectedContigs', [])
}

function handleHistoryChange(taskId: string, item?: SampleOption): void {
  emit('update:selectedTaskId', taskId)
  emit('history-selected', taskId, item)
}

function clearUploadedFile(): void {
  clearPasteTimer()
  internalFileName.value = ''
}

defineExpose({
  clearUploadedFile,
})
</script>

<template>
  <div class="unified-bio-input">
    <!-- 1. 来源切换标签栏 -->
    <div class="input-tabs-header">
      <div class="wb-tabs-bar source-tabs">
        <button
          type="button"
          class="wb-tab-btn soft"
          :class="{ active: props.mode === 'upload' }"
          @click="switchMode('upload')"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="17 8 12 3 7 8" />
            <line x1="12" y1="3" x2="12" y2="15" />
          </svg>
          <span>{{ props.uploadLabel }}</span>
        </button>

        <button
          type="button"
          class="wb-tab-btn soft"
          :class="{ active: props.mode === 'paste' }"
          @click="switchMode('paste')"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <polyline points="4 7 4 4 20 4 20 7" />
            <line x1="9" y1="20" x2="15" y2="20" />
            <line x1="12" y1="4" x2="12" y2="20" />
          </svg>
          <span>{{ props.pasteLabel }}</span>
        </button>

        <button
          type="button"
          class="wb-tab-btn soft"
          :class="{ active: props.mode === 'assembly' }"
          @click="switchMode('assembly')"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" />
          </svg>
          <span>{{ props.assemblyLabel }}</span>
        </button>

        <button
          v-if="props.showDirectoryMode"
          type="button"
          class="wb-tab-btn soft"
          :class="{ active: props.mode === 'directory' }"
          data-testid="bio-input-tab-directory"
          @click="switchMode('directory')"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
          </svg>
          <span>{{ props.directoryLabel }}</span>
        </button>
      </div>

      <slot name="tabs-extra" />
    </div>

    <!-- 2. 主体输入面板 -->
    <div class="source-content">
      <!-- 2.1 本地文件上传 / 拖拽 -->
      <div
        v-if="props.mode === 'upload'"
        class="wb-drop-zone drop-col"
        :class="{ dragging: isDragging, 'has-file': Boolean(internalFileName || props.fastaPath) }"
        @click="handleUploadClick"
        @dragover.prevent="isDragging = true"
        @dragleave.prevent="isDragging = false"
        @drop.prevent="handleFileDrop"
      >
        <input
          ref="fileInputRef"
          type="file"
          hidden
          :accept="props.accept"
          @change="handleFileSelected"
        />
        <div class="drop-icon">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#3b82f6" stroke-width="1.8">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
            <polyline points="14 2 14 8 20 8" />
            <line x1="12" y1="18" x2="12" y2="12" />
            <polyline points="9 15 12 12 15 15" />
          </svg>
        </div>
        <div class="drop-text">
          <template v-if="isUploading">
            <span class="file-name-highlight">正在上传序列文件至服务端...</span>
          </template>
          <template v-else-if="internalFileName || props.fastaPath">
            <span class="file-name-highlight">{{ internalFileName || props.fastaPath }}</span>
            <span v-if="props.fastaPath" class="file-path-hint" :title="props.fastaPath">
              {{ props.fastaPath }}
            </span>
            <span class="sub-tip">点击重新选择或拖拽替换文件</span>
          </template>
          <template v-else>
            <span class="main-tip">{{ props.uploadTip }}</span>
            <span class="sub-tip">{{ props.uploadSubTip }}</span>
          </template>
        </div>
      </div>

      <!-- 2.2 文本粘贴 -->
      <div v-else-if="props.mode === 'paste'" class="paste-zone">
        <div class="paste-header">
          <span class="paste-tip">{{ props.pasteTip }}</span>
          <div class="paste-actions">
            <span class="char-count">{{ props.fastaContent?.length || 0 }} 字符</span>
            <button type="button" class="clear-btn" @click="clearPasteData">清空</button>
          </div>
        </div>
        <textarea
          :value="props.fastaContent"
          :placeholder="props.pastePlaceholder"
          :rows="props.pasteRows"
          class="wb-textarea fasta-textarea"
          @input="handlePasteInput"
        ></textarea>
      </div>

      <!-- 2.3 批量目录导入插槽 -->
      <div v-else-if="props.mode === 'directory'">
        <slot name="directory-panel" />
      </div>

      <!-- 2.4 历史组装 / 注释产物导入 -->
      <div v-else class="wb-surface-muted assembly-zone">
        <div v-if="props.isHistoryLoading" class="zone-msg">{{ props.historyLoadingText }}</div>
        <div v-else-if="props.historyOptions.length === 0" class="zone-msg">
          {{ props.historyEmptyText }}
        </div>
        <div v-else class="assembly-select-wrapper">
          <label class="select-label">{{ props.historyLabel }}</label>
          <SearchableSampleSelect
            :model-value="props.selectedTaskId"
            :options="props.historyOptions"
            :placeholder="props.historyPlaceholder"
            :show-import-option="false"
            search-placeholder="搜索任务名称 / ID / 样本类型..."
            empty-text="未找到匹配的历史任务"
            count-unit="个历史任务"
            @change="handleHistoryChange"
          />
          <div v-if="props.fastaPath" class="selected-path-hint">
            {{ props.historyPathLabel }} {{ props.fastaPath }}
          </div>
        </div>
      </div>
    </div>

    <!-- 3. 序列预检加载与多 Contig 筛选器（目录批量模式不显示单文件 Contig 条） -->
    <template v-if="props.mode !== 'directory'">
      <div v-if="props.isInspecting" class="inspect-loading-banner">
        <div class="mini-spin"></div>
        <span>{{ props.inspectLoadingText }}</span>
      </div>

      <ContigSelector
        v-else-if="props.showContigSelector && props.inspectedContigs.length > 1"
        :contigs="props.inspectedContigs"
        :total-length="props.inspectTotalLength"
        :overall-gc="props.inspectGc"
        @update:selection="(ids) => emit('update:selectedContigs', ids)"
      />

      <div
        v-else-if="props.showSingleContigBar && props.inspectedContigs.length === 1 && props.inspectedContigs[0]"
        class="single-contig-bar"
      >
        已解析单条序列: <strong>{{ props.inspectedContigs[0].id }}</strong>
        <span>长度 {{ props.inspectedContigs[0].length_bp.toLocaleString() }} bp</span>
        <span>GC {{ props.inspectedContigs[0].gc_content }}%</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.unified-bio-input {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.input-tabs-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  border-bottom: 1px solid #e2e8f0;
  padding-bottom: 10px;
  flex-wrap: wrap;
}

.source-tabs {
  display: flex;
  gap: 6px;
}

.wb-tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.drop-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 22px 16px;
}

.drop-col.has-file {
  border-color: #10b981;
  background: #f0fdf4;
}

.drop-text {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: center;
}

.file-name-highlight {
  font-size: 14px;
  font-weight: 700;
  color: #065f46;
}

.file-path-hint,
.selected-path-hint {
  font-size: 11px;
  color: #047857;
  background: #d1fae5;
  padding: 2px 8px;
  border-radius: 4px;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.main-tip {
  font-size: 13px;
  color: #334155;
  font-weight: 500;
}

.sub-tip {
  font-size: 11px;
  color: #94a3b8;
}

.paste-zone {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.paste-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.paste-tip {
  font-size: 12px;
  color: #64748b;
}

.paste-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.char-count {
  font-size: 11px;
  color: #94a3b8;
  font-weight: 600;
}

.clear-btn {
  background: transparent;
  border: none;
  color: #ef4444;
  font-size: 11px;
  cursor: pointer;
  font-weight: 600;
}

.fasta-textarea {
  font-size: 12px;
  line-height: 1.5;
}

.assembly-select-wrapper {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.select-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}

.zone-msg {
  font-size: 12px;
  color: #64748b;
  text-align: center;
  padding: 8px 0;
}

.inspect-loading-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  padding: 10px 14px;
  color: #1d4ed8;
  font-size: 12px;
  font-weight: 600;
}

.mini-spin {
  width: 14px;
  height: 14px;
  border: 2px solid #93c5fd;
  border-top-color: #1d4ed8;
  border-radius: 50%;
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

.single-contig-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  align-items: center;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 14px;
  font-size: 12px;
  color: #334155;
}
</style>
