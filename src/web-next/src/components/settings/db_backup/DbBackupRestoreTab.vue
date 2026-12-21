<script setup lang="ts">
import { ref } from 'vue'
import type { DbBackupInspectResponse } from '../../../bridge/domains/dbBackup'
import { shouldSubmitOnEnter } from '../../../utils/ime'
import { formatBytes, formatTimestamp } from './useDbBackupPanel'

const props = defineProps<{
  sourcePath: string
  inspecting: boolean
  inspectResult: DbBackupInspectResponse | null
  selectedRestoreIds: string[]
  restoreCompanionAssets: boolean
  rewriteAbsPaths: boolean
  isElectronDesktop: boolean
  uploadingArchive: boolean
  busy: boolean
  submitting: boolean
}>()

const emit = defineEmits<{
  (e: 'update:sourcePath', val: string): void
  (e: 'update:restoreCompanionAssets', val: boolean): void
  (e: 'update:rewriteAbsPaths', val: boolean): void
  (e: 'browse-folder'): void
  (e: 'browse-archive'): void
  (e: 'upload-archive', file: File | null): void
  (e: 'inspect'): void
  (e: 'toggle-item', dbId: string, checked: boolean): void
  (e: 'start-restore'): void
}>()

const fileInputRef = ref<HTMLInputElement | null>(null)

function onInputKeydown(event: KeyboardEvent) {
  if (shouldSubmitOnEnter(event)) {
    emit('inspect')
  }
}

function triggerFileUpload() {
  fileInputRef.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  emit('upload-archive', file)
  input.value = ''
}

function isSelected(dbId: string): boolean {
  return props.selectedRestoreIds.includes(dbId)
}

function formatTableCounts(counts: Record<string, number>): string {
  const entries = Object.entries(counts)
  if (entries.length === 0) return ''
  return entries
    .slice(0, 3)
    .map(([tbl, cnt]) => `${tbl}: ${cnt}`)
    .join(' · ')
}
</script>

<template>
  <div>
    <!-- 第一步：选择备份来源 -->
    <div class="p-card">
      <h3 class="backup-group-title" style="margin-bottom: 10px">第一步：选择备份来源并校验</h3>
      <div class="backup-source-actions">
        <button
          v-if="isElectronDesktop"
          type="button"
          class="p-btn p-btn-outline backup-btn-sm"
          @click="emit('browse-folder')"
        >
          选择备份文件夹
        </button>
        <button
          v-if="isElectronDesktop"
          type="button"
          class="p-btn p-btn-outline backup-btn-sm"
          @click="emit('browse-archive')"
        >
          选择本地压缩包 (.biobak.zip)
        </button>
        <button
          type="button"
          class="p-btn p-btn-outline backup-btn-sm"
          :disabled="uploadingArchive"
          @click="triggerFileUpload"
        >
          {{ uploadingArchive ? '上传校验中...' : '上传备份压缩包' }}
        </button>
        <input
          ref="fileInputRef"
          type="file"
          accept=".zip"
          class="sr-only-input"
          @change="onFileChange"
        />
      </div>

      <div class="backup-path-row">
        <input
          type="text"
          class="backup-input"
          placeholder="填写备份文件夹或 .biobak.zip 的完整路径"
          :value="sourcePath"
          @input="emit('update:sourcePath', ($event.target as HTMLInputElement).value)"
          @keydown="onInputKeydown"
        />
        <button
          type="button"
          class="p-btn p-btn-primary backup-btn-sm"
          data-testid="inspect-backup-btn"
          :disabled="inspecting || !sourcePath.trim()"
          @click="emit('inspect')"
        >
          {{ inspecting ? '校验中...' : '校验并预览' }}
        </button>
      </div>
      <p class="backup-hint">校验过程不会修改任何现有数据；仅读取清单并核对文件完整性。</p>
    </div>

    <!-- 第二步：预览与选择恢复 -->
    <div v-if="inspectResult" class="p-card">
      <div class="backup-group-header">
        <div>
          <h3 class="backup-group-title">第二步：勾选需要恢复的数据库</h3>
          <p class="backup-group-subtitle">
            可以只恢复其中某一个数据库，未勾选的数据库不会受到任何影响。
          </p>
        </div>
        <span class="backup-badge" :class="inspectResult.valid ? 'ok' : 'err'">
          {{ inspectResult.valid ? '完整性校验通过' : '存在异常条目' }}
        </span>
      </div>

      <div class="backup-meta-grid">
        <div class="backup-meta-cell">
          <label>备份时间</label>
          <span>{{ formatTimestamp(inspectResult.created_at) }}</span>
        </div>
        <div class="backup-meta-cell">
          <label>备份格式</label>
          <span>{{ inspectResult.package_mode === 'zip' ? '单文件压缩包' : '文件夹包' }}</span>
        </div>
        <div class="backup-meta-cell">
          <label>源软件版本</label>
          <span>{{ inspectResult.app_version || '未记录' }}</span>
        </div>
        <div class="backup-meta-cell">
          <label>备注</label>
          <span>{{ inspectResult.note || (inspectResult.is_pre_restore ? '恢复前自动留底' : '无') }}</span>
        </div>
      </div>

      <div v-if="inspectResult.path_mismatch" class="backup-warn" style="margin-bottom: 12px">
        检测到该备份来自其他安装目录（{{ inspectResult.source_project_root }}）。勾选下方“自动修正历史任务路径”可让注释与结构预测任务继续正常打开结果文件。
      </div>

      <div class="backup-list">
        <div
          v-for="entry in inspectResult.entries"
          :key="entry.db_id"
          class="backup-item-row"
        >
          <input
            type="checkbox"
            :data-testid="`restore-check-${entry.db_id}`"
            :checked="isSelected(entry.db_id)"
            :disabled="!entry.valid || entry.current_locked"
            :aria-label="`选择恢复 ${entry.name}`"
            @change="emit('toggle-item', entry.db_id, ($event.target as HTMLInputElement).checked)"
          />
          <div class="backup-item-info">
            <div class="backup-item-title-row">
              <span class="backup-item-name">{{ entry.name }}</span>
              <span class="backup-badge" :class="entry.valid ? 'ok' : 'err'">
                {{ entry.valid ? '可恢复' : '校验失败' }}
              </span>
              <span v-if="entry.current_locked" class="backup-badge warn">
                {{ entry.lock_reason || '运行中' }}
              </span>
              <span v-if="entry.supports_path_rewrite" class="backup-badge info">支持路径修正</span>
            </div>
            <div class="backup-item-desc">
              {{ entry.kind === 'reference' ? `参考库 · ${entry.file_count} 个文件` : formatTableCounts(entry.table_counts) || 'SQLite 数据库' }}
            </div>
            <ul v-if="entry.issues.length > 0" class="backup-issue-list">
              <li v-for="(issue, idx) in entry.issues" :key="idx">{{ issue }}</li>
            </ul>
          </div>
          <div class="backup-item-stats">
            <strong>{{ formatBytes(entry.size_bytes) }}</strong>
            <span class="backup-item-sub">
              {{ entry.current_exists ? `当前 ${formatBytes(entry.current_size_bytes)}` : '本机暂无' }}
            </span>
          </div>
        </div>
      </div>

      <div class="backup-option-row">
        <label class="backup-checkbox-label">
          <input
            type="checkbox"
            :checked="restoreCompanionAssets"
            @change="emit('update:restoreCompanionAssets', ($event.target as HTMLInputElement).checked)"
          />
          <span>同时恢复菌毒种库附件与同步快照</span>
        </label>
        <label class="backup-checkbox-label">
          <input
            type="checkbox"
            :checked="rewriteAbsPaths"
            @change="emit('update:rewriteAbsPaths', ($event.target as HTMLInputElement).checked)"
          />
          <span>源目录路径不同时自动修正历史任务路径</span>
        </label>
      </div>

      <div class="backup-summary-bar" style="margin-top: 14px">
        <div class="backup-summary-text">
          已选 <strong>{{ selectedRestoreIds.length }}</strong> 个数据库；恢复前将自动保留现有数据副本。
        </div>
        <button
          type="button"
          class="p-btn backup-btn-danger"
          data-testid="start-restore-btn"
          :disabled="selectedRestoreIds.length === 0 || busy || submitting"
          @click="emit('start-restore')"
        >
          {{ submitting ? '正在启动...' : '恢复所选数据库（恢复前自动留底）' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped src="./dbBackupPanel.css"></style>
