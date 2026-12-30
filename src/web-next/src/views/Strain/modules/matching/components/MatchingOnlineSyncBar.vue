<script setup lang="ts">
/**
 * MatchingOnlineSyncBar - 配型谱在线表格建表、推送与拉取同步紧凑操作条
 * 支持下载双工作表模板/现有数据（.xlsx）、一键推送配型明细与二维矩阵至远端表格、
 * 以及手动触发从在线表格拉取并刷新本地配型矩阵与台账裂解计数。
 */
import { computed, onMounted, ref } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  BiobankConnectorRecord,
  MatchingConflictSample,
} from '../../../../../bridge/domains/biobankConnectors'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { useStrainStore } from '../../../../../stores/strain'
import { createLogger } from '../../../../../utils/logger'
import { formatMatchingConflictSamples } from '../../connectors/composables/useConnectorsWorkspace'

const logger = createLogger('MatchingOnlineSyncBar')

const props = defineProps<{
  panelId: string | null
}>()

const emit = defineEmits<{
  (e: 'synced'): void
  (e: 'create-connector'): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()
const strainStore = useStrainStore()

const connectors = ref<BiobankConnectorRecord[]>([])
const selectedConnectorId = ref<string>('')
const loadingConnectors = ref(false)
const pushing = ref(false)
const pulling = ref(false)

const matchingConnectors = computed(() =>
  connectors.value.filter(
    (c) =>
      c.enabled &&
      c.target_type === 'matching_assays' &&
      (c.plugin_id === 'tencent_docs_browser' || c.plugin_id === 'local_file_sync')
  )
)

const selectedConnector = computed(
  () => matchingConnectors.value.find((c) => c.id === selectedConnectorId.value) ?? null
)

async function loadMatchingConnectors(): Promise<void> {
  const bridge = getBridge() as unknown as Record<string, unknown>
  if (typeof bridge.listBiobankConnectors !== 'function') return
  loadingConnectors.value = true
  try {
    const res = await (bridge.listBiobankConnectors as () => Promise<{ connectors?: BiobankConnectorRecord[] }>)()
    connectors.value = Array.isArray(res?.connectors) ? res.connectors : []
    if (!matchingConnectors.value.some((c) => c.id === selectedConnectorId.value)) {
      selectedConnectorId.value = matchingConnectors.value[0]?.id ?? ''
    }
  } catch (err) {
    logger.warn('加载配型连接器列表失败:', err)
  } finally {
    loadingConnectors.value = false
  }
}

function formatSheetLabel(sheetId?: string | null): string {
  const clean = String(sheetId || '').trim()
  if (!clean || clean === '__all_matching_sheets__') return '全部分属配型矩阵'
  return clean
}

function downloadWorkbook(
  includeData: boolean,
  exportMode: 'compact_matrix' | 'archive_full' = 'compact_matrix'
): void {
  const bridge = getBridge() as unknown as Record<string, unknown>
  let url = ''
  if (typeof bridge.getMatchingOnlineTemplateUrl === 'function') {
    url = (
      bridge.getMatchingOnlineTemplateUrl as (
        p?: string | null,
        inc?: boolean,
        mode?: 'compact_matrix' | 'archive_full'
      ) => string
    )(props.panelId, includeData, exportMode)
  } else {
    const sp = new URLSearchParams()
    if (props.panelId) sp.set('panel_id', props.panelId)
    sp.set('include_data', String(includeData))
    sp.set('export_mode', exportMode)
    url = `/api/biobank/matching/online-template/download?${sp.toString()}`
  }
  const link = document.createElement('a')
  link.href = url
  link.download = !includeData
    ? 'phage_host_matching_template.xlsx'
    : exportMode === 'archive_full'
      ? 'phage_host_matching_archive_full.xlsx'
      : 'phage_host_matching_sync_workbook.xlsx'
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  const msg = !includeData
    ? '已触发下载空白配型模板 (.xlsx)。'
    : exportMode === 'archive_full'
      ? '已触发导出完整历史明细归档（含全部 19 列与阴性测定记录）。'
      : '已触发导出按种属分表（<属码>-矩阵 + <属码>-汇总）的 Excel，可在腾讯文档直接导入建表。'
  appStore.showNotification(msg, 'success')
}

async function handlePushToRemote(forceOverwrite = false): Promise<void> {
  const conn = selectedConnector.value
  if (!conn || (!forceOverwrite && pushing.value) || pulling.value) return
  const bridge = getBridge() as unknown as Record<string, unknown>
  if (typeof bridge.pushMatchingToConnector !== 'function') return
  pushing.value = true
  try {
    const fn = bridge.pushMatchingToConnector as (
      cid: string,
      payload: { panel_id?: string | null; sync_matrix_sheet?: boolean; force_overwrite?: boolean }
    ) => Promise<{
      ok?: boolean
      verified?: boolean
      conflict?: boolean
      conflict_scope?: string
      conflict_samples?: MatchingConflictSample[]
      error_code?: string
      error?: string
      message?: string
    }>
    const payload: { panel_id?: string | null; sync_matrix_sheet?: boolean; force_overwrite?: boolean } = {
      panel_id: props.panelId,
      sync_matrix_sheet: true,
    }
    if (forceOverwrite) {
      payload.force_overwrite = true
    }
    const res = await fn(conn.id, payload)
    if (!forceOverwrite && (res?.error_code === 'remote_conflict' || res?.conflict)) {
      const scope = res.conflict_scope
      const otherPanel = scope === 'other_panel'
      const sampleSuffix = formatMatchingConflictSamples(res.conflict_samples)
      const ok = await confirmDialog.confirm({
        title: otherPanel ? '远端还有其它实验的数据' : '检测到远端在线表格有新改动',
        message: otherPanel
          ? `${res?.message || '远端存在其它实验的数据。'}${sampleSuffix}\n\n继续推送会用当前实验的数据覆盖整张表，是否继续？`
          : `${res?.message || '远端在线表格存在本地尚未拉取的变更。'} 建议先取消并点「从在线表格拉取同步」合并；若确认本地为准，可强制覆盖远端。${sampleSuffix}`,
        confirmText: otherPanel ? '覆盖其它实验并推送' : '仍以本地覆盖远端',
        cancelText: otherPanel ? '取消' : '取消（先去拉取同步）',
        danger: true,
      })
      if (ok) {
        await handlePushToRemote(true)
      } else {
        appStore.showNotification('已取消推送，请先点击「从在线表格拉取同步」合并远端改动。', 'info')
      }
      return
    }
    if (!res || res.ok === false || res.error) {
      appStore.showNotification(`推送配型在线表失败: ${res?.message || res?.error || '未知错误'}`, 'error')
      return
    }
    if (res.verified === false) {
      appStore.showNotification(
        `推送已提交但远端核验未通过：${res.message || '请确认在线表是否完整落盘后重新推送'}`,
        'warning'
      )
      await loadMatchingConnectors()
      return
    }
    appStore.showNotification(res.message || '已推送配型矩阵与结果汇总至在线表格', 'success')
    await loadMatchingConnectors()
  } finally {
    if (!forceOverwrite) {
      pushing.value = false
    } else {
      pushing.value = false
    }
  }
}

async function handlePullFromRemote(): Promise<void> {
  const conn = selectedConnector.value
  if (!conn || pushing.value || pulling.value) return
  const bridge = getBridge() as unknown as Record<string, unknown>
  if (typeof bridge.checkConnectorNow !== 'function') return
  pulling.value = true
  try {
    // 拉取前先预检：远端与本地读数不同的行会被覆盖，先提示用户确认
    const previewFn = bridge.previewBiobankSync as
      | ((payload: {
          connector_id: string
          target_type: string
          panel_id?: string | null
          conflict_strategy: string
          force_refresh: boolean
        }) => Promise<unknown>)
      | undefined
    let previewFresh = false
    if (typeof previewFn === 'function') {
      try {
        const previewRaw = await previewFn({
          connector_id: conn.id,
          target_type: 'matching_assays',
          panel_id: props.panelId,
          conflict_strategy: 'overwrite_remote',
          force_refresh: true,
        })
        const preview = previewRaw as {
          success?: boolean
          counts?: { field_changed?: number; ambiguous_duplicate?: number }
          preview_items?: Array<{ status?: string; phage_name?: string; host_name?: string }>
        }
        if (preview?.success !== false) {
          previewFresh = true
        }
        const changed = Number(preview?.counts?.field_changed ?? 0)
        const ambiguous = Number(preview?.counts?.ambiguous_duplicate ?? 0)
        if (preview?.success !== false && (changed > 0 || ambiguous > 0)) {
          const items = (preview.preview_items || [])
            .filter((item) => item.status === 'conflict')
            .slice(0, 10)
            .map((item) => `${item.phage_name || ''} × ${item.host_name || ''}`)
          const parts: string[] = []
          if (changed > 0) {
            parts.push(
              `远端有 ${changed} 行与本地读数不同，拉取后将用远端值覆盖本地：\n` +
                `${items.join('\n')}${changed > items.length ? `\n… 共 ${changed} 行` : ''}`
            )
          }
          if (ambiguous > 0) {
            parts.push(`另有 ${ambiguous} 行同实验内存在重复测定键，本次将跳过不覆盖。`)
          }
          const confirmed = await confirmDialog.confirm({
            title: '拉取将覆盖本地冲突读数',
            message: parts.join('\n\n'),
            confirmText: '覆盖并拉取',
            cancelText: '取消',
            danger: true,
          })
          if (!confirmed) return
        }
      } catch (err) {
        logger.warn('在线配型表拉取前冲突预检异常，将直接强制刷新拉取', err)
      }
    }

    const fn = bridge.checkConnectorNow as (
      cid: string,
      payload: { force_refresh: boolean; force_sync: boolean }
    ) => Promise<{
      ok?: boolean
      error?: string
      status?: string
      changed?: boolean
      total_rows?: number
      conflict_count?: number
      preserved_local_count?: number
      run?: {
        inserted_count?: number
        updated_count?: number
        deleted_count?: number
        conflict_count?: number
        preserved_local_count?: number
      } | null
    }>
    const res = await fn(conn.id, { force_refresh: !previewFresh, force_sync: true })
    if (!res || res.ok === false || res.error) {
      appStore.showNotification(`拉取在线配型表失败: ${res?.error || '未知错误'}`, 'error')
      return
    }
    const run = res.run
    const ins = run?.inserted_count ?? 0
    const upd = run?.updated_count ?? 0
    const del = run?.deleted_count ?? 0
    const conflictCount = res.conflict_count ?? run?.conflict_count ?? 0
    const preservedLocal = res.preserved_local_count ?? run?.preserved_local_count ?? 0
    if (res.status === 'conflict' || conflictCount > 0) {
      appStore.showNotification(
        `已拉取无冲突变更（新增 ${ins} 条，更新 ${upd} 条），并保护 ${Math.max(conflictCount, preservedLocal)} 条本地未推送冲突读数未覆盖；请先推送或前往连接器向导处理。`,
        'warning'
      )
    } else if (res.changed || ins > 0 || upd > 0 || del > 0) {
      const localSuffix = preservedLocal > 0 ? `，已保留 ${preservedLocal} 条本地未推送读数` : ''
      appStore.showNotification(
        `已从在线表拉取同步：新增 ${ins} 条，更新 ${upd} 条，清理 ${del} 条${localSuffix}。`,
        preservedLocal > 0 ? 'warning' : 'success'
      )
    } else {
      appStore.showNotification(`远端配型表无变更（共核验 ${res.total_rows ?? 0} 条）。`, 'info')
    }
    if (typeof strainStore.loadLysisLinkSummary === 'function') {
      await strainStore.loadLysisLinkSummary()
    }
    emit('synced')
  } finally {
    pulling.value = false
  }
}

onMounted(() => {
  void loadMatchingConnectors()
})
</script>

<template>
  <div class="wb-surface-muted online-sync-bar" data-testid="matching-online-sync-bar">
    <div v-if="matchingConnectors.length === 0" class="sync-onboarding">
      <div class="onboarding-text">
        <strong>快速在腾讯文档新建在线配型表：</strong>
        <span>
          1. 先导出按种属分表的配型工作簿（主表为二维配型矩阵如 SMBS-矩阵，支持改格后双向回拉；次表为当前有效结果汇总 SMBS-汇总）；2. 导入腾讯文档后新建连接器绑定链接；3. 完整 19 列历史实验明细可按需导出归档。
        </span>
      </div>
      <div class="sync-actions">
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="download-matching-xlsx-btn"
          @click="downloadWorkbook(true, 'compact_matrix')"
        >
          下载配型表格 (.xlsx)
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="download-matching-archive-btn"
          title="导出包含 19 列全部原始测定的历史归档工作簿"
          @click="downloadWorkbook(true, 'archive_full')"
        >
          完整历史归档 (.xlsx)
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="download-matching-empty-tpl-btn"
          @click="downloadWorkbook(false)"
        >
          下载空白模板
        </button>
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="create-matching-connector-btn"
          @click="emit('create-connector')"
        >
          + 新建配型在线连接器
        </button>
      </div>
    </div>

    <div v-else class="sync-connected">
      <label class="conn-picker">
        <span>在线表格连接器</span>
        <select
          v-model="selectedConnectorId"
          class="wb-select"
          data-testid="matching-connector-select"
        >
          <option v-for="conn in matchingConnectors" :key="conn.id" :value="conn.id">
            {{ conn.name }} ({{ formatSheetLabel(conn.auto_sync_sheet_id) }})
          </option>
        </select>
      </label>

      <span v-if="selectedConnector?.last_sync_at" class="sync-time-hint">
        最近同步: {{ selectedConnector.last_sync_at.replace('T', ' ').slice(0, 19) }}
      </span>

      <div class="sync-actions">
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="push-matching-remote-btn"
          :disabled="pushing || pulling"
          @click="handlePushToRemote()"
        >
          {{ pushing ? '推送中...' : '推送到在线表格（矩阵+汇总）' }}
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="pull-matching-remote-btn"
          :disabled="pushing || pulling"
          @click="handlePullFromRemote"
        >
          {{ pulling ? '拉取中...' : '从在线表格拉取同步' }}
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="download-matching-xlsx-btn"
          @click="downloadWorkbook(true, 'compact_matrix')"
        >
          导出 (.xlsx)
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="download-matching-archive-btn"
          title="导出包含 19 列全部原始测定的历史归档工作簿"
          @click="downloadWorkbook(true, 'archive_full')"
        >
          完整历史归档
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.online-sync-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 0.78rem;
}

.sync-onboarding,
.sync-connected {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.onboarding-text {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  color: var(--text-primary);
  flex: 1;
  min-width: 260px;
}

.conn-picker {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: var(--text-primary);
}

.sync-time-hint {
  font-size: 0.74rem;
  color: var(--text-muted);
}

.sync-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
</style>
