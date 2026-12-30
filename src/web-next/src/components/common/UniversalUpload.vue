<script setup lang="ts">
/**
 * UniversalUpload - 通用文件上传/拖拽组件
 * 核心逻辑：屏蔽 Electron 和 Web 环境差异，统一输出后端可访问的文件路径
 */
import { computed, ref } from 'vue'
import { useLocalFileTransfer } from '../../composables/useLocalFileTransfer'
import { useAppStore } from '../../stores/app'
import AppIcon, { isAppIconName, type AppIconName } from './AppIcon.vue'

interface Props {
  accept?: string // 例如 ".fasta,.fas"
  multiple?: boolean
  label?: string
  icon?: string
  type: 'fasta' | 'tree' | 'all' // 用于 Electron 过滤器的标识
}

const props = withDefaults(defineProps<Props>(), {
  accept: '*',
  multiple: true,
  label: '点击或拖拽文件至此处',
  icon: '',
  type: 'all'
})

const resolvedIconName = computed<AppIconName | null>(() => {
  const custom = (props.icon || '').trim()
  if (custom) {
    return isAppIconName(custom) ? custom : null
  }
  if (props.type === 'fasta') return 'dna'
  if (props.type === 'tree') return 'tree'
  return 'upload'
})

const emit = defineEmits<{
  (e: 'success', paths: string[]): void
  (e: 'error', msg: string): void
}>()

const appStore = useAppStore()
const { openNativeFileDialog, resolveBatchFilePaths } = useLocalFileTransfer()
const fileInputRef = ref<HTMLInputElement | null>(null)
const isDragging = ref(false)

const isProcessing = ref(false)

/**
 * 核心处理逻辑：将 File 对象数组转化为后端路径数组
 */
async function processFiles(files: File[]) {
  if (isProcessing.value) return

  const processedPaths: string[] = []
  isProcessing.value = true
  appStore.showNotification(`正在处理 ${files.length} 个文件...`, 'info')

  try {
    const resolvedList = await resolveBatchFilePaths(files)
    for (const item of resolvedList) {
      if (item.paths && item.paths.length > 0) {
        processedPaths.push(...item.paths)
      } else if (item.path) {
        processedPaths.push(item.path)
      } else {
        appStore.showNotification(
          `上传失败: ${item.file.name} - ${item.error || '未授权或后端无响应'}`,
          'error'
        )
      }
    }

    if (processedPaths.length > 0) {
      emit('success', processedPaths)
    }
  } catch (err) {
    emit('error', `文件处理异常: ${err}`)
  } finally {
    isProcessing.value = false
  }
}

/**
 * 点击触发：区分 Electron 和 Web
 */
async function handleClick() {
  if (typeof window !== 'undefined' && window.electronAPI) {
    const paths = await openNativeFileDialog(props.type, props.multiple)
    if (paths && paths.length > 0) {
      emit('success', paths)
    }
    return
  }
  fileInputRef.value?.click()
}

function onFileChange(e: Event) {
  const target = e.target as HTMLInputElement
  if (target.files && target.files.length > 0) {
    processFiles(Array.from(target.files))
    target.value = '' // 清空以便下次触发
  }
}

function handleDrop(e: DragEvent) {
  isDragging.value = false
  if (e.dataTransfer?.files.length) {
    processFiles(Array.from(e.dataTransfer.files))
  } else {
    isProcessing.value = false // 兜底：防止空的 drop 行为锁死组件
  }
}
</script>

<template>
  <div 
    class="universal-upload-zone"
    :class="{ 'is-dragging': isDragging }"
    @click="handleClick"
    @dragover.prevent="isDragging = true"
    @dragleave.prevent="isDragging = false"
    @drop.prevent="handleDrop"
  >
    <input 
      type="file" 
      ref="fileInputRef" 
      style="display: none" 
      :multiple="multiple" 
      :accept="accept"
      @change="onFileChange"
    />
    
    <div class="upload-inner">
      <span class="upload-icon">
        <AppIcon v-if="resolvedIconName" :name="resolvedIconName" :size="30" />
        <template v-else>{{ icon }}</template>
      </span>
      <span class="upload-text">{{ label }}</span>
      <slot name="extra"></slot>
    </div>
  </div>
</template>

<style scoped>
.universal-upload-zone {
  border: 2px dashed var(--border-strong);
  border-radius: 12px;
  padding: 32px 20px;
  text-align: center;
  transition: all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
  background: var(--bg-surface);
  cursor: pointer;
  position: relative;
  overflow: hidden;
}

.universal-upload-zone:hover {
  border-color: var(--accent-blue);
  background: var(--accent-blue-soft);
}

.universal-upload-zone.is-dragging {
  border-color: var(--accent-blue);
  background: var(--accent-blue-soft);
  transform: scale(1.02);
  box-shadow: 0 10px 25px -5px rgba(37, 99, 235, 0.1);
}

.upload-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  pointer-events: none;
}

.upload-icon {
  font-size: 2rem;
  transition: transform 0.2s;
}

.universal-upload-zone:hover .upload-icon {
  transform: translateY(-4px);
}

.upload-text {
  font-size: 0.85rem;
  color: var(--text-muted);
  font-weight: 600;
}
</style>
