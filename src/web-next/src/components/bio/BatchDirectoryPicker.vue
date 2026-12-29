<script setup lang="ts">
/**
 * BatchDirectoryPicker - 通用本地目录（含子目录）批量文件发现与勾选组件
 * 纯 props/emits 驱动，可供前噬菌体发现、功能注释、尾型预测、泛基因组等模块直接复用。
 */
import { computed, ref } from 'vue'
import { useLocalFileTransfer } from '../../composables/useLocalFileTransfer'
import { shouldSubmitOnEnter } from '../../utils/ime'
import { BioAlertBanner, BioEmptyState } from '../ui'

export interface BatchDirectoryFileItem {
  path: string
  relative_path: string
  name: string
  parent_dir: string
  size_bytes: number
  format?: string
  suggested_task_name?: string
}

const props = withDefaults(
  defineProps<{
    directoryPath: string
    recursive: boolean
    isScanning: boolean
    truncated?: boolean
    scanError?: string
    files: BatchDirectoryFileItem[]
    selectedPaths: string[]
    placeholder?: string
    hintText?: string
    emptyTip?: string
    noFilesTip?: string
    scanningTip?: string
  }>(),
  {
    truncated: false,
    scanError: '',
    placeholder: '选择或粘贴本地文件夹路径（也可直接拖入文件夹）',
    hintText: '自动识别 .fasta / .fa / .fna / .fsa / .gbk / .gbff 及 .gz 压缩序列，跳过隐藏目录',
    emptyTip: '点击「浏览目录」或直接拖入包含多个序列文件的文件夹，即可批量扫描所有子目录文件。',
    noFilesTip: '当前目录下未发现支持的序列文件。',
    scanningTip: '正在扫描目录及子目录中的序列文件...',
  }
)

const emit = defineEmits<{
  (e: 'update:directoryPath', val: string): void
  (e: 'update:recursive', val: boolean): void
  (e: 'update:selectedPaths', val: string[]): void
  (e: 'browse'): void
  (e: 'scan', dirPath?: string): void
}>()

const { resolveNativeFilePath } = useLocalFileTransfer()
const keyword = ref<string>('')
const isDragging = ref<boolean>(false)

const selectedSet = computed(() => new Set(props.selectedPaths))

const filteredFiles = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return props.files
  return props.files.filter(
    (f) =>
      f.relative_path.toLowerCase().includes(kw) ||
      f.name.toLowerCase().includes(kw) ||
      (f.suggested_task_name || '').toLowerCase().includes(kw)
  )
})

const subdirCount = computed(() => {
  const dirs = new Set<string>()
  for (const f of props.files) {
    if (f.parent_dir) dirs.add(f.parent_dir)
  }
  return dirs.size
})

function formatFileSize(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

function emitOrderedSelection(next: Set<string>): void {
  emit(
    'update:selectedPaths',
    props.files.filter((f) => next.has(f.path)).map((f) => f.path)
  )
}

function toggleFile(path: string, checked: boolean): void {
  const next = new Set(props.selectedPaths)
  if (checked) next.add(path)
  else next.delete(path)
  emitOrderedSelection(next)
}

function selectAllFiltered(): void {
  const next = new Set(props.selectedPaths)
  for (const f of filteredFiles.value) next.add(f.path)
  emitOrderedSelection(next)
}

function clearFiltered(): void {
  const removeSet = new Set(filteredFiles.value.map((f) => f.path))
  emit(
    'update:selectedPaths',
    props.selectedPaths.filter((p) => !removeSet.has(p))
  )
}

function invertFiltered(): void {
  const next = new Set(props.selectedPaths)
  for (const f of filteredFiles.value) {
    if (next.has(f.path)) next.delete(f.path)
    else next.add(f.path)
  }
  emitOrderedSelection(next)
}

function onPathKeydown(e: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(e)) return
  e.preventDefault()
  if (props.directoryPath.trim()) {
    emit('scan', props.directoryPath.trim())
  }
}

function onRecursiveChange(e: Event): void {
  const checked = (e.target as HTMLInputElement).checked
  emit('update:recursive', checked)
  if (props.directoryPath.trim()) {
    emit('scan', props.directoryPath.trim())
  }
}

function handleFolderDrop(e: DragEvent): void {
  isDragging.value = false
  const file = e.dataTransfer?.files?.[0]
  if (!file) return
  const droppedPath = resolveNativeFilePath(file)
  if (droppedPath) {
    emit('update:directoryPath', droppedPath)
    emit('scan', droppedPath)
  }
}

function formatBadgeLabel(fmt?: string): string {
  const low = (fmt || '').toLowerCase()
  if (low === 'genbank' || low === 'gbk') return 'GBK'
  if (low) return low.toUpperCase()
  return 'FILE'
}
</script>

<template>
  <div
    class="dir-batch-panel"
    :class="{ dragging: isDragging }"
    @dragover.prevent="isDragging = true"
    @dragleave.prevent="isDragging = false"
    @drop.prevent="handleFolderDrop"
  >
    <div class="dir-picker-row">
      <input
        :value="props.directoryPath"
        type="text"
        class="wb-input dir-path-input"
        :placeholder="props.placeholder"
        data-testid="phage-dir-path-input"
        @input="emit('update:directoryPath', ($event.target as HTMLInputElement).value)"
        @keydown="onPathKeydown"
      />
      <button
        type="button"
        class="wb-btn-outline"
        data-testid="phage-dir-browse-btn"
        @click="emit('browse')"
      >
        浏览目录
      </button>
      <button
        type="button"
        class="wb-btn-primary"
        :disabled="props.isScanning || !props.directoryPath.trim()"
        data-testid="phage-dir-scan-btn"
        @click="emit('scan', props.directoryPath.trim())"
      >
        {{ props.isScanning ? '扫描中...' : '扫描文件' }}
      </button>
    </div>

    <div class="dir-options-row">
      <label class="dir-check-label">
        <input
          type="checkbox"
          :checked="props.recursive"
          data-testid="phage-dir-recursive-checkbox"
          @change="onRecursiveChange"
        />
        <span>递归扫描所有子目录</span>
      </label>
      <span class="dir-hint">{{ props.hintText }}</span>
    </div>

    <BioAlertBanner v-if="props.scanError" tone="error" :message="props.scanError" compact />

    <BioEmptyState v-else-if="props.isScanning" :title="props.scanningTip" compact icon="search" />

    <div v-else-if="props.files.length > 0" class="dir-files-box">
      <div class="dir-list-toolbar">
        <div class="dir-summary-text">
          共发现 <strong>{{ props.files.length }}</strong> 个文件
          <template v-if="subdirCount > 0">（分布于 {{ subdirCount }} 个子目录）</template>，
          已勾选 <strong>{{ props.selectedPaths.length }}</strong> 个
        </div>
        <div class="dir-list-actions">
          <input
            v-model="keyword"
            type="text"
            class="wb-input dir-filter-input"
            placeholder="过滤文件名或子目录..."
          />
          <button type="button" class="mini-link-btn" @click="selectAllFiltered">全选</button>
          <button type="button" class="mini-link-btn" @click="invertFiltered">反选</button>
          <button type="button" class="mini-link-btn" @click="clearFiltered">清空</button>
        </div>
      </div>

      <BioAlertBanner
        v-if="props.truncated"
        tone="warning"
        compact
        :message="`目录下匹配文件数量超过单次扫描上限，已仅列出前 ${props.files.length} 个文件；建议按子目录分批导入。`"
      />

      <div class="dir-file-list">
        <label
          v-for="item in filteredFiles"
          :key="item.path"
          class="dir-file-row"
          :class="{ selected: selectedSet.has(item.path) }"
        >
          <input
            type="checkbox"
            :checked="selectedSet.has(item.path)"
            data-testid="phage-dir-file-checkbox"
            @change="toggleFile(item.path, ($event.target as HTMLInputElement).checked)"
          />
          <span class="file-rel-path" :title="item.path">{{ item.relative_path }}</span>
          <span v-if="item.format" class="file-fmt-tag" :class="item.format">
            {{ formatBadgeLabel(item.format) }}
          </span>
          <span class="file-size-text">{{ formatFileSize(item.size_bytes) }}</span>
        </label>
        <BioEmptyState v-if="filteredFiles.length === 0" title="无匹配筛选条件的文件" compact icon="search" />
      </div>
    </div>

    <BioEmptyState v-else-if="props.directoryPath.trim()" :title="props.noFilesTip" compact icon="inbox" />

    <BioEmptyState v-else :title="props.emptyTip" compact icon="inbox" />
  </div>
</template>

<style scoped>
.dir-batch-panel {
  border: 1px dashed #cbd5e1;
  border-radius: 10px;
  background: #f8fafc;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  transition: border-color 0.2s, background 0.2s;
}

.dir-batch-panel.dragging {
  border-color: #2563eb;
  background: #eff6ff;
}

.dir-picker-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.dir-path-input {
  flex: 1;
  min-width: 0;
  height: 34px;
  font-size: 12px;
}

.dir-options-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.dir-check-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: #1e293b;
  cursor: pointer;
}

.dir-hint {
  font-size: 11px;
  color: #64748b;
}

.dir-error-banner {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12px;
}

.dir-warn-banner {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 11px;
}

.dir-empty-box {
  text-align: center;
  padding: 16px 12px;
  font-size: 12px;
  color: #64748b;
}

.dir-files-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dir-list-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.dir-summary-text {
  font-size: 12px;
  color: #334155;
}

.dir-list-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.dir-filter-input {
  width: 170px;
  height: 28px;
  font-size: 11px;
}

.mini-link-btn {
  border: 1px solid #cbd5e1;
  background: white;
  color: #334155;
  border-radius: 5px;
  padding: 3px 8px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.mini-link-btn:hover {
  border-color: #2563eb;
  color: #2563eb;
}

.dir-file-list {
  max-height: 210px;
  overflow-y: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: white;
}

.dir-file-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid #f1f5f9;
  font-size: 12px;
  color: #1e293b;
  cursor: pointer;
}

.dir-file-row:last-child {
  border-bottom: none;
}

.dir-file-row.selected {
  background: #f0f9ff;
}

.file-rel-path {
  flex: 1;
  min-width: 0;
  font-family: ui-monospace, 'Consolas', monospace;
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-fmt-tag {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eff6ff;
  color: #1d4ed8;
}

.file-fmt-tag.genbank {
  background: #ecfdf5;
  color: #047857;
}

.file-size-text {
  flex-shrink: 0;
  font-size: 11px;
  color: #64748b;
  font-family: ui-monospace, 'Consolas', monospace;
  min-width: 62px;
  text-align: right;
}

.dir-no-match {
  text-align: center;
  padding: 14px;
  font-size: 12px;
  color: #94a3b8;
}
</style>
