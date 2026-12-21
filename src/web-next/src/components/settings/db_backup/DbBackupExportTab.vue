<script setup lang="ts">
import type { DbBackupCatalogItem, DbBackupGroup, DbBackupPackageMode } from '../../../bridge/domains/dbBackup'
import { formatBytes } from './useDbBackupPanel'

interface GroupBucket {
  id: DbBackupGroup
  title: string
  subtitle: string
  items: DbBackupCatalogItem[]
}

const props = defineProps<{
  groupedCatalog: GroupBucket[]
  selectedIds: string[]
  selectedTotalBytes: number
  exportDir: string
  defaultBackupDir: string
  packageMode: DbBackupPackageMode
  includeCompanionAssets: boolean
  exportNote: string
  zipDisabledBySize: boolean
  diskSpaceWarning: string
  isElectronDesktop: boolean
  busy: boolean
  submitting: boolean
}>()

const emit = defineEmits<{
  (e: 'update:exportDir', val: string): void
  (e: 'update:packageMode', val: DbBackupPackageMode): void
  (e: 'update:includeCompanionAssets', val: boolean): void
  (e: 'update:exportNote', val: string): void
  (e: 'toggle-item', dbId: string, checked: boolean): void
  (e: 'toggle-group', group: DbBackupGroup): void
  (e: 'browse-dir'): void
  (e: 'reset-dir'): void
  (e: 'start-export'): void
  (e: 'quick-export', item: DbBackupCatalogItem): void
}>()

function isSelected(dbId: string): boolean {
  return props.selectedIds.includes(dbId)
}

function isGroupAllSelected(group: GroupBucket): boolean {
  const available = group.items.filter((it) => it.exists)
  return available.length > 0 && available.every((it) => props.selectedIds.includes(it.db_id))
}
</script>

<template>
  <div>
    <!-- 导出选项卡片 -->
    <div class="p-card">
      <div class="backup-toolbar-grid">
        <div class="backup-field">
          <span class="backup-field-label">保存格式</span>
          <div class="backup-mode-group">
            <label class="backup-radio-label">
              <input
                type="radio"
                name="backup-package-mode"
                value="directory"
                data-testid="mode-dir"
                :checked="packageMode === 'directory'"
                @change="emit('update:packageMode', 'directory')"
              />
              <span>文件夹包（推荐，适合移动硬盘与大型参考库）</span>
            </label>
            <label class="backup-radio-label" :class="{ disabled: zipDisabledBySize }">
              <input
                type="radio"
                name="backup-package-mode"
                value="zip"
                data-testid="mode-zip"
                :checked="packageMode === 'zip'"
                :disabled="zipDisabledBySize"
                @change="emit('update:packageMode', 'zip')"
              />
              <span>单文件压缩包 (.biobak.zip，限 2 GB 以内)</span>
            </label>
          </div>
          <p v-if="zipDisabledBySize" class="backup-hint">
            当前勾选总体积超过 2 GB，已自动选用文件夹包模式。
          </p>
        </div>

        <div class="backup-field">
          <label class="backup-field-label" for="db-backup-dest-dir">导出目标目录</label>
          <div class="backup-path-row">
            <input
              id="db-backup-dest-dir"
              type="text"
              class="backup-input"
              :value="exportDir"
              :placeholder="defaultBackupDir || '请输入备份保存目录'"
              @input="emit('update:exportDir', ($event.target as HTMLInputElement).value)"
            />
            <button
              v-if="isElectronDesktop"
              type="button"
              class="p-btn p-btn-outline backup-btn-sm"
              @click="emit('browse-dir')"
            >
              选择目录
            </button>
            <button
              type="button"
              class="p-btn p-btn-outline backup-btn-sm"
              @click="emit('reset-dir')"
            >
              默认目录
            </button>
          </div>
          <p class="backup-hint">可选择移动硬盘目录，便于换机迁移与异地保存。</p>
        </div>
      </div>

      <div class="backup-option-row">
        <label class="backup-checkbox-label">
          <input
            type="checkbox"
            :checked="includeCompanionAssets"
            @change="emit('update:includeCompanionAssets', ($event.target as HTMLInputElement).checked)"
          />
          <span>菌毒种库同时备份样本附件与同步历史快照</span>
        </label>
        <input
          type="text"
          class="backup-input"
          style="max-width: 320px"
          placeholder="备注（可选，例如：换机迁移前全量备份）"
          :value="exportNote"
          @input="emit('update:exportNote', ($event.target as HTMLInputElement).value)"
        />
      </div>

      <div v-if="diskSpaceWarning" class="backup-warn">{{ diskSpaceWarning }}</div>
    </div>

    <!-- 分组数据库列表 -->
    <div v-for="group in groupedCatalog" :key="group.id" class="p-card">
      <div class="backup-group-header">
        <div>
          <h3 class="backup-group-title">{{ group.title }}</h3>
          <p class="backup-group-subtitle">{{ group.subtitle }}</p>
        </div>
        <button
          type="button"
          class="p-btn p-btn-outline backup-btn-sm"
          @click="emit('toggle-group', group.id)"
        >
          {{ isGroupAllSelected(group) ? '取消本组' : '全选本组' }}
        </button>
      </div>

      <div class="backup-list">
        <div
          v-for="item in group.items"
          :key="item.db_id"
          class="backup-item-row"
          :class="{ missing: !item.exists }"
        >
          <input
            type="checkbox"
            :data-testid="`export-check-${item.db_id}`"
            :checked="isSelected(item.db_id)"
            :disabled="!item.exists"
            :aria-label="`选择 ${item.name}`"
            @change="emit('toggle-item', item.db_id, ($event.target as HTMLInputElement).checked)"
          />

          <div class="backup-item-info">
            <div class="backup-item-title-row">
              <span class="backup-item-name">{{ item.name }}</span>
              <span v-if="!item.exists" class="backup-badge">未部署</span>
              <span v-else-if="item.locked" class="backup-badge warn">{{ item.lock_reason || '运行中' }}</span>
              <span v-else class="backup-badge ok">就绪</span>
              <span v-if="item.has_companion_assets" class="backup-badge info">含附件/快照</span>
            </div>
            <div class="backup-item-desc">{{ item.description }}</div>
            <div class="backup-item-path">{{ item.rel_display }}</div>
          </div>

          <div class="backup-item-stats">
            <strong>{{ item.exists ? formatBytes(item.size_bytes) : '-' }}</strong>
            <span class="backup-item-sub">
              {{ item.kind === 'reference' ? `${item.file_count} 个文件` : item.last_modified }}
            </span>
          </div>

          <button
            type="button"
            class="p-btn p-btn-outline backup-btn-sm"
            :data-testid="`quick-export-${item.db_id}`"
            :disabled="!item.exists || busy || submitting"
            @click="emit('quick-export', item)"
          >
            备份
          </button>
        </div>
      </div>
    </div>

    <!-- 底部汇总提交条 -->
    <div class="p-card">
      <div class="backup-summary-bar">
        <div class="backup-summary-text">
          已选 <strong>{{ selectedIds.length }}</strong> 个数据库，估算总大小
          <strong>{{ formatBytes(selectedTotalBytes) }}</strong>
        </div>
        <button
          type="button"
          class="p-btn p-btn-primary"
          data-testid="start-export-btn"
          :disabled="selectedIds.length === 0 || busy || submitting"
          @click="emit('start-export')"
        >
          {{ submitting ? '正在启动...' : '开始导出所选数据库' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped src="./dbBackupPanel.css"></style>
