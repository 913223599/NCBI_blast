<script setup lang="ts">
import { BioEmptyState, BioStatusBadge, BioTabs, type BioTabItem } from '../ui'
import DbBackupExportTab from './db_backup/DbBackupExportTab.vue'
import DbBackupRestoreTab from './db_backup/DbBackupRestoreTab.vue'
import { useDbBackupPanel } from './db_backup/useDbBackupPanel'

const {
  activeTab,
  loadingCatalog,
  loadingHistory,
  groupedCatalog,
  historyItems,
  defaultBackupDir,
  maxZipExportBytes,
  selectedExportIds,
  selectedExportTotalBytes,
  exportDir,
  packageMode,
  includeCompanionAssets,
  exportNote,
  submittingExport,
  zipDisabledBySize,
  diskSpaceWarning,
  isElectronDesktop,
  restoreSourcePath,
  inspecting,
  inspectResult,
  selectedRestoreIds,
  restoreCompanionAssets,
  rewriteAbsPaths,
  uploadingArchive,
  submittingRestore,
  currentJob,
  hasRunningJob,
  cancelling,
  refreshAll,
  toggleExportItem,
  toggleExportGroup,
  browseExportDir,
  resetExportDir,
  startSelectedExport,
  quickExportSingle,
  inspectSource,
  browseRestoreFolder,
  browseRestoreArchive,
  handleArchiveUpload,
  toggleRestoreItem,
  startSelectedRestore,
  cancelCurrentJob,
  openPath,
  downloadCurrentArchive,
  loadHistoryForRestore,
  deleteHistoryItem,
  formatBytes,
  formatTimestamp,
} = useDbBackupPanel()

const backupTabs: BioTabItem[] = [
  { value: 'export', label: '导出备份' },
  { value: 'restore', label: '校验与恢复' },
]

function onSelectBackupTab(val: string): void {
  activeTab.value = val === 'restore' ? 'restore' : 'export'
}
</script>

<template>
  <div class="panel">
    <header class="panel-header">
      <div class="backup-header-row">
        <div>
          <h2>数据库备份与恢复</h2>
          <p class="desc">
            自由选择任意单个或多个数据库进行一致性导出备份、完整性校验与安全恢复（恢复前自动留底）。
          </p>
        </div>
        <div class="backup-header-actions">
          <button
            v-if="defaultBackupDir"
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            @click="openPath(defaultBackupDir)"
          >
            打开备份目录
          </button>
          <button
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            :disabled="loadingCatalog"
            @click="refreshAll"
          >
            刷新清单
          </button>
        </div>
      </div>
    </header>

    <!-- 实时进度与任务结果横幅 -->
    <div
      v-if="currentJob"
      class="p-card backup-job-banner"
      :class="`status-${currentJob.status}`"
    >
      <div class="job-banner-top">
        <div>
          <div class="job-title">
            {{ currentJob.kind === 'export' ? '数据库导出任务' : '数据库恢复任务' }}
            <BioStatusBadge
              :status="currentJob.status"
              :label="
                currentJob.status === 'running'
                  ? '执行中'
                  : currentJob.status === 'success'
                    ? '已完成'
                    : currentJob.status === 'cancelled'
                      ? '已取消'
                      : '失败'
              "
              size="xs"
              style="margin-left: 8px"
            />
          </div>
          <div class="job-msg">{{ currentJob.message }}</div>
        </div>
        <div class="job-actions">
          <button
            v-if="currentJob.status === 'running'"
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            data-testid="cancel-backup-job"
            :disabled="cancelling"
            @click="cancelCurrentJob"
          >
            {{ cancelling ? '取消中...' : '取消任务' }}
          </button>
          <button
            v-if="currentJob.status === 'success' && currentJob.output_path"
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            @click="openPath(currentJob.output_path)"
          >
            打开位置
          </button>
          <button
            v-if="currentJob.status === 'success' && currentJob.package_mode === 'zip' && currentJob.kind === 'export'"
            type="button"
            class="p-btn p-btn-primary backup-btn-sm"
            @click="downloadCurrentArchive"
          >
            下载压缩包
          </button>
          <button
            v-if="currentJob.status === 'success' && currentJob.pre_restore_path"
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            @click="openPath(currentJob.pre_restore_path)"
          >
            查看留底副本
          </button>
        </div>
      </div>

      <div v-if="currentJob.status === 'running'" class="p-progress-bar">
        <div class="fill" :style="{ width: `${currentJob.progress}%` }"></div>
      </div>
      <div class="job-meta-row">
        <span>
          进度 {{ currentJob.progress }}%
          <template v-if="currentJob.total_bytes">
            · {{ formatBytes(currentJob.processed_bytes) }} / {{ formatBytes(currentJob.total_bytes) }}
          </template>
        </span>
        <span v-if="currentJob.output_path">{{ currentJob.output_path }}</span>
      </div>
    </div>

    <!-- 功能页签 -->
    <div class="backup-tabs-wrap">
      <BioTabs
        :model-value="activeTab"
        :items="backupTabs"
        aria-label="备份与恢复模式"
        @update:model-value="onSelectBackupTab"
      />
    </div>

    <DbBackupExportTab
      v-if="activeTab === 'export'"
      :grouped-catalog="groupedCatalog"
      :selected-ids="selectedExportIds"
      :selected-total-bytes="selectedExportTotalBytes"
      :export-dir="exportDir"
      :default-backup-dir="defaultBackupDir"
      :package-mode="packageMode"
      :include-companion-assets="includeCompanionAssets"
      :export-note="exportNote"
      :zip-disabled-by-size="zipDisabledBySize"
      :disk-space-warning="diskSpaceWarning"
      :is-electron-desktop="isElectronDesktop"
      :busy="hasRunningJob"
      :submitting="submittingExport"
      @update:export-dir="exportDir = $event"
      @update:package-mode="packageMode = $event"
      @update:include-companion-assets="includeCompanionAssets = $event"
      @update:export-note="exportNote = $event"
      @toggle-item="toggleExportItem"
      @toggle-group="toggleExportGroup"
      @browse-dir="browseExportDir"
      @reset-dir="resetExportDir"
      @start-export="startSelectedExport"
      @quick-export="quickExportSingle"
    />

    <DbBackupRestoreTab
      v-else
      :source-path="restoreSourcePath"
      :inspecting="inspecting"
      :inspect-result="inspectResult"
      :selected-restore-ids="selectedRestoreIds"
      :restore-companion-assets="restoreCompanionAssets"
      :rewrite-abs-paths="rewriteAbsPaths"
      :is-electron-desktop="isElectronDesktop"
      :uploading-archive="uploadingArchive"
      :busy="hasRunningJob"
      :submitting="submittingRestore"
      @update:source-path="restoreSourcePath = $event"
      @update:restore-companion-assets="restoreCompanionAssets = $event"
      @update:rewrite-abs-paths="rewriteAbsPaths = $event"
      @browse-folder="browseRestoreFolder"
      @browse-archive="browseRestoreArchive"
      @upload-archive="handleArchiveUpload"
      @inspect="inspectSource()"
      @toggle-item="toggleRestoreItem"
      @start-restore="startSelectedRestore"
    />

    <!-- 本地历史备份与恢复前留底列表 -->
    <div class="p-card">
      <div class="backup-group-header">
        <div>
          <h3 class="backup-group-title">本地备份与恢复前自动留底</h3>
          <p class="backup-group-subtitle">
            默认目录：{{ defaultBackupDir || '加载中...' }}（单文件压缩包上限 {{ formatBytes(maxZipExportBytes) }}）
          </p>
        </div>
      </div>

      <div v-if="loadingHistory && historyItems.length === 0" class="backup-empty">
        正在读取本地备份记录...
      </div>
      <BioEmptyState
        v-else-if="historyItems.length === 0"
        title="暂无本地备份快照"
        description="默认备份目录暂无历史快照。导出后或执行恢复留底时将显示在此处。"
        compact
        icon="history"
      />
      <div v-else class="backup-list">
        <div v-for="item in historyItems" :key="item.path" class="backup-item-row">
          <div class="backup-item-info">
            <div class="backup-item-title-row">
              <span class="backup-item-name">{{ item.name }}</span>
              <BioStatusBadge
                v-if="item.is_pre_restore"
                status="warning"
                label="恢复前自动留底"
                size="xs"
              />
              <BioStatusBadge
                status="info"
                :label="item.package_mode === 'zip' ? '压缩包' : '文件夹包'"
                size="xs"
              />
            </div>
            <div class="backup-item-desc">
              {{ item.db_names.join('、') || `${item.entry_count} 个数据库` }}
              <template v-if="item.note"> · {{ item.note }}</template>
            </div>
            <div class="backup-item-path">{{ formatTimestamp(item.created_at) }}</div>
          </div>
          <div class="backup-item-stats">
            <strong>{{ formatBytes(item.size_bytes) }}</strong>
            <span class="backup-item-sub">{{ item.entry_count }} 个库</span>
          </div>
          <div class="backup-history-actions">
            <button
              type="button"
              class="p-btn p-btn-outline backup-btn-sm"
              :data-testid="`load-history-${item.backup_id}`"
              @click="loadHistoryForRestore(item)"
            >
              载入恢复
            </button>
            <button
              type="button"
              class="p-btn p-btn-outline backup-btn-sm"
              :data-testid="`open-history-${item.backup_id}`"
              @click="openPath(item.path)"
            >
              打开目录
            </button>
            <button
              type="button"
              class="p-btn p-btn-outline backup-btn-sm"
              :data-testid="`delete-history-${item.backup_id}`"
              @click="deleteHistoryItem(item)"
            >
              删除
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped src="./db_backup/dbBackupPanel.css"></style>
