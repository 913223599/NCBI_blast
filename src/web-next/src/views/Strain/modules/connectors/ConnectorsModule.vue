<script setup lang="ts">
/**
 * ConnectorsModule - 在线文档与数据插件子工作台主入口
 * 集成数据源连接器配置、向导式差异同步、能力插件市场与本地离线快照回看。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useI18n } from '../../../../locales'
import ConnectorConfigModal from './components/ConnectorConfigModal.vue'
import PluginCatalogPanel from './components/PluginCatalogPanel.vue'
import SyncPreviewDrawer from './components/SyncPreviewDrawer.vue'
import { useConnectorsWorkspace } from './composables/useConnectorsWorkspace'

interface SnapshotDatasetShape {
  headers?: unknown[]
  rows?: unknown[][]
  source_label?: string
  fetched_at?: string
}

const { t } = useI18n()
const {
  plugins,
  connectors,
  syncRuns,
  remoteCatalogUrl,
  remoteCatalogItems,
  activeTab,
  editingConnector,
  syncTargetConnector,
  selectedSnapshot,
  loading,
  configModalOpen,
  presetPluginId,
  testingConnectorId,
  selectedSnapshotRun,
  matchingPanels,
  loadPlugins,
  refreshAll,
  openCreateConnector,
  openEditConnector,
  closeConfigModal,
  openSyncWizard,
  closeSyncWizard,
  openQuickClipboardSync,
  testConnector,
  deleteConnector,
  handleConnectorSaved,
  handleSyncCommitted,
  openSnapshot,
  closeSnapshot,
} = useConnectorsWorkspace()

const snapshotDialogRef = ref<HTMLDialogElement | null>(null)

const pluginNameMap = computed(() => {
  const map = new Map<string, string>()
  for (const p of plugins.value) {
    map.set(p.plugin_id, p.manifest.name)
  }
  return map
})

const connectorNameMap = computed(() => {
  const map = new Map<string, string>()
  for (const c of connectors.value) {
    map.set(c.id, c.name)
  }
  return map
})

const snapshotTable = computed<{ headers: string[]; rows: string[][] }>(() => {
  const snap = selectedSnapshot.value
  if (!snap) return { headers: [], rows: [] }
  const dataset = (snap.dataset as SnapshotDatasetShape | undefined) ?? undefined
  if (dataset && Array.isArray(dataset.headers) && Array.isArray(dataset.rows)) {
    return {
      headers: dataset.headers.map((h) => String(h ?? '')),
      rows: dataset.rows.map((r) => (Array.isArray(r) ? r.map((c) => String(c ?? '')) : [String(r ?? '')])),
    }
  }
  const normalized = Array.isArray(snap.normalized_rows)
    ? (snap.normalized_rows as Array<Record<string, unknown>>)
    : []
  if (normalized.length === 0) return { headers: [], rows: [] }
  const headers = Object.keys(normalized[0] ?? {})
  const rows = normalized.map((item) => headers.map((h) => String(item[h] ?? '')))
  return { headers, rows }
})

const snapshotMeta = computed(() => {
  const snap = selectedSnapshot.value
  const dataset = (snap?.dataset as SnapshotDatasetShape | undefined) ?? undefined
  return {
    runId: String(snap?.run_id ?? selectedSnapshotRun.value?.id ?? '-'),
    sourceLabel: String(dataset?.source_label ?? '-'),
    fetchedAt: String(dataset?.fetched_at ?? selectedSnapshotRun.value?.started_at ?? '-'),
    relPath: String(selectedSnapshotRun.value?.snapshot_rel_path ?? '-'),
  }
})

function formatTargetModel(targetType: string): string {
  return targetType === 'strain_records' ? '菌毒种台账' : '配型谱'
}

function formatSyncStatus(status: string | null): string {
  if (status === 'completed') return '成功'
  if (status === 'failed') return '失败'
  if (status === 'running') return '同步中'
  return '尚未同步'
}

function syncStatusChipClass(status: string | null): string {
  if (status === 'completed') return 'ok'
  if (status === 'failed') return 'warn'
  if (status === 'running') return 'info'
  return ''
}

function formatTime(iso: string | null): string {
  if (!iso) return '尚未同步'
  return iso.replace('T', ' ').slice(0, 19)
}

function formatSecretHints(masked: Record<string, string>): Array<[string, string]> {
  return Object.entries(masked ?? {})
}

function syncSnapshotDialog(isOpen: boolean): void {
  const dialog = snapshotDialogRef.value
  if (!dialog) return
  if (isOpen) {
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') {
        dialog.showModal()
      } else {
        dialog.setAttribute('open', '')
      }
    }
    return
  }
  if (dialog.open || dialog.hasAttribute('open')) {
    if (typeof dialog.close === 'function') {
      dialog.close('cancel')
    } else {
      dialog.removeAttribute('open')
    }
  }
}

watch(
  () => Boolean(selectedSnapshot.value),
  async (open) => {
    await nextTick()
    syncSnapshotDialog(open)
  }
)

onMounted(() => {
  void refreshAll()
})
</script>

<template>
  <div class="connectors-workspace">
    <!-- 顶部操作栏 -->
    <header class="wb-card top-bar">
      <div class="top-bar-title">
        <h2>在线文档与数据插件</h2>
        <p>连接腾讯文档、飞书多维表格、本地表格文件或剪贴板数据，支持差异预检与离线快照留档。</p>
      </div>
      <div class="top-bar-actions">
        <button
          type="button"
          class="wb-btn-primary"
          data-testid="connectors-new-btn"
          @click="openCreateConnector()"
        >
          + 新建数据源连接器
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          data-testid="connectors-quick-clipboard-btn"
          @click="openQuickClipboardSync"
        >
          从剪贴板快速粘贴同步
        </button>
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="loading"
          data-testid="connectors-refresh-btn"
          @click="refreshAll"
        >
          {{ loading ? '刷新中...' : '刷新状态' }}
        </button>
      </div>
    </header>

    <!-- 3 个子标签页 -->
    <nav class="wb-tabs-bar" aria-label="连接器子工作台导航">
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'sources' }"
        data-testid="connectors-tab-sources"
        @click="activeTab = 'sources'"
      >
        {{ t('strain.connectors.tab_sources') }}
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'plugins' }"
        data-testid="connectors-tab-plugins"
        @click="activeTab = 'plugins'"
      >
        {{ t('strain.connectors.tab_plugins') }}
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'snapshots' }"
        data-testid="connectors-tab-snapshots"
        @click="activeTab = 'snapshots'"
      >
        {{ t('strain.connectors.tab_snapshots') }}
      </button>
    </nav>

    <!-- Tab 1: 数据连接器与同步 -->
    <section v-if="activeTab === 'sources'" class="tab-panel">
      <div
        v-if="connectors.length === 0"
        class="wb-card empty-state"
        data-testid="connectors-empty-state"
      >
        <h3>暂未配置在线文档或数据连接器</h3>
        <p>选择下方任意常用数据源立即创建连接，或使用零配置剪贴板直接粘贴配型矩阵。</p>
        <div class="quick-create-row">
          <button
            type="button"
            class="wb-btn-outline"
            @click="openCreateConnector('tencent_docs_openapi')"
          >
            快速创建：腾讯文档
          </button>
          <button
            type="button"
            class="wb-btn-outline"
            @click="openCreateConnector('feishu_bitable')"
          >
            快速创建：飞书多维表格
          </button>
          <button
            type="button"
            class="wb-btn-outline"
            @click="openCreateConnector('local_file_sync')"
          >
            快速创建：本地同步
          </button>
          <button
            type="button"
            class="wb-btn-primary"
            @click="openQuickClipboardSync"
          >
            快速开始：剪贴板粘贴
          </button>
        </div>
      </div>

      <div v-else class="connector-grid">
        <article
          v-for="conn in connectors"
          :key="conn.id"
          class="wb-card connector-card"
        >
          <div class="card-header">
            <div class="card-title-block">
              <h3 class="connector-name">{{ conn.name }}</h3>
              <div class="chip-row">
                <span class="wb-chip info">{{ pluginNameMap.get(conn.plugin_id) || conn.plugin_id }}</span>
                <span class="wb-chip">{{ formatTargetModel(conn.target_type) }}</span>
                <span v-if="!conn.enabled" class="wb-chip warn">已停用</span>
              </div>
            </div>
            <span class="wb-chip" :class="syncStatusChipClass(conn.last_sync_status)">
              {{ formatSyncStatus(conn.last_sync_status) }}
            </span>
          </div>

          <div class="meta-rows">
            <div class="meta-item">
              <span class="meta-label">上次同步：</span>
              <span class="meta-val">{{ formatTime(conn.last_sync_at) }}</span>
            </div>
            <div v-if="formatSecretHints(conn.masked_secrets).length > 0" class="meta-item">
              <span class="meta-label">脱敏凭据：</span>
              <span class="secret-hints">
                <code v-for="[key, mask] in formatSecretHints(conn.masked_secrets)" :key="key" class="secret-chip">
                  {{ key }}: {{ mask }}
                </code>
              </span>
            </div>
            <div v-if="conn.last_error" class="meta-item error-hint">
              最近异常：{{ conn.last_error }}
            </div>
          </div>

          <div class="card-actions">
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="testingConnectorId === conn.id"
              :data-testid="`connector-test-${conn.id}`"
              @click="testConnector(conn.id)"
            >
              {{ testingConnectorId === conn.id ? '测试中...' : '测试连通' }}
            </button>
            <button
              type="button"
              class="wb-btn-primary"
              :data-testid="`connector-sync-${conn.id}`"
              @click="openSyncWizard(conn)"
            >
              向导同步
            </button>
            <button
              type="button"
              class="wb-btn-outline"
              :data-testid="`connector-edit-${conn.id}`"
              @click="openEditConnector(conn)"
            >
              编辑
            </button>
            <button
              type="button"
              class="wb-btn-outline danger"
              :data-testid="`connector-delete-${conn.id}`"
              @click="deleteConnector(conn)"
            >
              删除
            </button>
          </div>
        </article>
      </div>
    </section>

    <!-- Tab 2: 能力插件市场 -->
    <section v-else-if="activeTab === 'plugins'" class="tab-panel">
      <PluginCatalogPanel
        v-model:remote-catalog-url="remoteCatalogUrl"
        v-model:remote-catalog-items="remoteCatalogItems"
        :plugins="plugins"
        @refresh="loadPlugins"
      />
    </section>

    <!-- Tab 3: 同步历史与本地快照 -->
    <section v-else class="tab-panel">
      <div v-if="syncRuns.length === 0" class="wb-card empty-state">
        <h3>暂无同步审计记录</h3>
        <p>完成任意连接器的向导同步后，系统会自动将原始数据归档至本地快照目录，便于离线追溯。</p>
      </div>

      <div v-else class="wb-card runs-card">
        <div class="table-wrap">
          <table class="runs-table">
            <thead>
              <tr>
                <th>同步时间</th>
                <th>连接器</th>
                <th>目标模型</th>
                <th>状态</th>
                <th>新增 / 更新 / 冲突 / 跳过</th>
                <th>本地快照路径</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="run in syncRuns" :key="run.id">
                <td>{{ formatTime(run.started_at) }}</td>
                <td>{{ connectorNameMap.get(run.connector_id) || run.connector_id }}</td>
                <td>{{ formatTargetModel(run.target_type) }}</td>
                <td>
                  <span class="wb-chip" :class="syncStatusChipClass(run.status)">
                    {{ formatSyncStatus(run.status) }}
                  </span>
                </td>
                <td>
                  <span class="stats-inline">
                    +{{ run.inserted_count }} / ~{{ run.updated_count }} / !{{ run.conflict_count }} / -{{ run.skipped_count }}
                  </span>
                </td>
                <td>
                  <code class="path-code">{{ run.snapshot_rel_path || '-' }}</code>
                </td>
                <td>
                  <button
                    type="button"
                    class="wb-btn-outline"
                    :disabled="!run.snapshot_rel_path"
                    :data-testid="`view-snapshot-${run.id}`"
                    @click="openSnapshot(run)"
                  >
                    查看快照
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- 本地快照回看弹窗 -->
    <dialog
      ref="snapshotDialogRef"
      class="snapshot-dialog"
      closedby="any"
      aria-labelledby="snapshot-modal-title"
      @close="closeSnapshot"
    >
      <div v-if="selectedSnapshot" class="snapshot-shell">
        <header class="wb-dialog-header">
          <div>
            <h3 id="snapshot-modal-title" class="snapshot-title">
              离线同步快照预览 ({{ snapshotMeta.runId }})
            </h3>
            <p class="snapshot-meta">
              来源: {{ snapshotMeta.sourceLabel }} · 时间: {{ formatTime(snapshotMeta.fetchedAt) }} · 路径: {{ snapshotMeta.relPath }}
            </p>
          </div>
          <button type="button" class="wb-btn-outline" @click="closeSnapshot">关闭</button>
        </header>
        <div class="wb-dialog-body">
          <div v-if="snapshotTable.headers.length === 0" class="empty-snapshot">
            快照中没有可渲染的行列数据。
          </div>
          <div v-else class="table-wrap">
            <table class="runs-table">
              <thead>
                <tr>
                  <th v-for="hdr in snapshotTable.headers" :key="hdr">{{ hdr }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, rIdx) in snapshotTable.rows" :key="rIdx">
                  <td v-for="(cell, cIdx) in row" :key="cIdx">{{ cell || '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </dialog>

    <!-- 动态连接器配置弹窗 -->
    <ConnectorConfigModal
      :open="configModalOpen"
      :plugins="plugins"
      :connector="editingConnector"
      :preset-plugin-id="presetPluginId"
      @close="closeConfigModal"
      @saved="handleConnectorSaved"
    />

    <!-- 向导同步抽屉 -->
    <SyncPreviewDrawer
      :open="Boolean(syncTargetConnector)"
      :connector="syncTargetConnector"
      :panels="matchingPanels"
      @close="closeSyncWizard"
      @committed="handleSyncCommitted"
    />
  </div>
</template>

<style scoped>
.connectors-workspace {
  display: flex;
  flex-direction: column;
  gap: 16px;
  height: 100%;
  min-height: 0;
  overflow-y: auto;
}

.top-bar {
  flex-direction: row;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 14px;
}

.top-bar-title h2 {
  margin: 0;
  font-size: 1.08rem;
  font-weight: 700;
  color: #0f172a;
}

.top-bar-title p {
  margin: 3px 0 0;
  font-size: 0.8rem;
  color: #64748b;
}

.top-bar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.tab-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.empty-state {
  align-items: center;
  text-align: center;
  padding: 36px 24px;
}

.empty-state h3 {
  margin: 0;
  font-size: 1rem;
  color: #1e293b;
}

.empty-state p {
  margin: 4px 0 0;
  font-size: 0.83rem;
  color: #64748b;
  max-width: 560px;
}

.quick-create-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 8px;
}

.connector-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
  gap: 14px;
}

.connector-card {
  gap: 12px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
}

.card-title-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.connector-name {
  margin: 0;
  font-size: 0.96rem;
  font-weight: 700;
  color: #0f172a;
}

.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.meta-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 0.8rem;
  color: #475569;
}

.meta-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.meta-label {
  color: #64748b;
}

.secret-hints {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.secret-chip {
  font-size: 0.72rem;
  padding: 1px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  color: #334155;
}

.error-hint {
  color: #b91c1c;
  font-size: 0.76rem;
}

.card-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: auto;
  padding-top: 8px;
  border-top: 1px solid #f1f5f9;
}

.runs-card {
  padding: 0;
  overflow: hidden;
}

.table-wrap {
  width: 100%;
  overflow-x: auto;
}

.runs-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.81rem;
}

.runs-table th,
.runs-table td {
  padding: 10px 14px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.runs-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.stats-inline {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: #334155;
}

.path-code {
  font-size: 0.74rem;
  color: #475569;
}

.snapshot-dialog {
  margin: auto;
  padding: 0;
  border: 1px solid #cbd5e1;
  border-radius: 12px;
  background: #ffffff;
  color: #0f172a;
  width: min(920px, calc(100vw - 32px));
  max-height: 86vh;
  box-shadow: 0 20px 44px rgba(15, 23, 42, 0.2);
}

.snapshot-dialog::backdrop {
  background: rgba(15, 23, 42, 0.5);
}

.snapshot-shell {
  display: flex;
  flex-direction: column;
  max-height: 86vh;
}

.snapshot-title {
  margin: 0;
  font-size: 0.98rem;
  font-weight: 700;
}

.snapshot-meta {
  margin: 3px 0 0;
  font-size: 0.76rem;
  color: #64748b;
}

.empty-snapshot {
  text-align: center;
  padding: 24px;
  color: #64748b;
}
</style>
