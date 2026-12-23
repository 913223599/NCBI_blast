<script setup lang="ts">
/**
 * ConnectorsModule - 在线文档与数据插件子工作台主入口
 * 集成数据源连接器配置、向导式差异同步、能力插件市场与本地离线快照回看。
 */
import { computed, getCurrentInstance, nextTick, onActivated, onMounted, ref, watch } from 'vue'
import { useI18n } from '../../../../locales'
import { safeCloseDialog, safeShowModal } from '../../../../utils/dialogHelper'
import ConnectorConfigModal from './components/ConnectorConfigModal.vue'
import PluginCatalogPanel from './components/PluginCatalogPanel.vue'
import SyncPreviewDrawer from './components/SyncPreviewDrawer.vue'
import RemoteLoginQrModal from '../../../../components/biobank/RemoteLoginQrModal.vue'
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
  presetTargetType,
  testingConnectorId,
  pushingConnectorId,
  pushingStrainConnectorId,
  browserLoginConnectorId,
  browserLoginStatusByConnectorId,
  remoteLoginConnector,
  closeRemoteLogin,
  refreshAllBrowserStatuses,
  formatBrowserLoginBadge,
  isBrowserLoginEffective,
  selectedSnapshotRun,
  matchingPanels,
  schedulerStatus,
  checkingConnectorId,
  savingAutoSyncConnectorId,
  togglingScheduler,
  cleaningRuns,
  loadPlugins,
  refreshAll,
  launchBrowserLogin,
  toggleSchedulerPause,
  saveConnectorAutoSync,
  checkConnectorNow,
  pushMatchingToConnector,
  pushStrainRecordsToConnector,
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
  deleteSyncRun,
  cleanupSyncRuns,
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
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const pad = (value: number): string => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

function formatSecretHints(masked: Record<string, string>): Array<[string, string]> {
  return Object.entries(masked ?? {})
}

function formatChangeStatus(status?: string | null): string {
  if (status === 'unchanged') return '最新无变更'
  if (status === 'synced') return '已同步更新'
  if (status === 'checking') return '检测中'
  if (status === 'error') return '检测异常'
  return '未检测'
}

function changeStatusChipClass(status?: string | null): string {
  if (status === 'unchanged' || status === 'synced') return 'ok'
  if (status === 'checking') return 'info'
  if (status === 'error') return 'warn'
  return ''
}

function handleAutoSyncToggle(
  conn: (typeof connectors.value)[number],
  event: Event
): void {
  const checked = (event.target as HTMLInputElement).checked
  const interval = Number(conn.sync_interval_minutes || 30)
  void saveConnectorAutoSync(conn, checked, interval)
}

function handleAutoSyncIntervalChange(
  conn: (typeof connectors.value)[number],
  event: Event
): void {
  const interval = Number((event.target as HTMLSelectElement).value || 30)
  const enabled = Boolean(conn.auto_sync_enabled)
  void saveConnectorAutoSync(conn, enabled, interval)
}

function syncSnapshotDialog(isOpen: boolean): void {
  if (isOpen) {
    safeShowModal(snapshotDialogRef.value)
  } else {
    safeCloseDialog(snapshotDialogRef.value, 'cancel')
  }
}

watch(
  () => Boolean(selectedSnapshot.value),
  async (open) => {
    await nextTick()
    syncSnapshotDialog(open)
  },
  { immediate: true }
)

const currentInstance = getCurrentInstance()

onMounted(async () => {
  await refreshAll()
  const globalProps = currentInstance?.appContext.config.globalProperties as
    | {
      $route?: { query?: Record<string, unknown> }
      $router?: { replace?: (loc: { query: Record<string, unknown> }) => Promise<unknown> | void }
    }
    | undefined
  const qCreate = typeof globalProps?.$route?.query?.create === 'string' ? globalProps.$route.query.create : ''
  const qPlugin = typeof globalProps?.$route?.query?.plugin === 'string' ? globalProps.$route.query.plugin : ''
  if (qCreate === 'matching_assays' || qCreate === 'strain_records') {
    openCreateConnector(qPlugin || 'tencent_docs_browser', qCreate)
    if (globalProps?.$router && typeof globalProps.$router.replace === 'function') {
      void globalProps.$router.replace({ query: {} })
    }
  }
  void nextTick(() => {
    if (selectedSnapshot.value && !snapshotDialogRef.value?.open) {
      safeShowModal(snapshotDialogRef.value)
    }
  })
})

onActivated(() => {
  void nextTick(() => {
    if (selectedSnapshot.value && !snapshotDialogRef.value?.open) {
      safeShowModal(snapshotDialogRef.value)
    }
  })
})
</script>

<template>
  <div class="connectors-workspace">
    <!-- 紧凑单行导航与操作栏（避免与工作台顶栏标题三重重复） -->
    <div class="wb-card connectors-toolbar">
      <nav class="wb-tabs-bar toolbar-tabs" aria-label="连接器子工作台导航">
        <button type="button" class="wb-tab-btn" :class="{ active: activeTab === 'sources' }"
          data-testid="connectors-tab-sources" @click="activeTab = 'sources'">
          {{ t('strain.connectors.tab_sources') }}
        </button>
        <button type="button" class="wb-tab-btn" :class="{ active: activeTab === 'plugins' }"
          data-testid="connectors-tab-plugins" @click="activeTab = 'plugins'">
          {{ t('strain.connectors.tab_plugins') }}
        </button>
        <button type="button" class="wb-tab-btn" :class="{ active: activeTab === 'snapshots' }"
          data-testid="connectors-tab-snapshots" @click="activeTab = 'snapshots'">
          {{ t('strain.connectors.tab_snapshots') }}
        </button>
      </nav>

      <div class="top-bar-actions">
        <button type="button" class="wb-btn-primary" data-testid="connectors-new-btn" @click="openCreateConnector()">
          + 新建数据源连接器
        </button>
        <button type="button" class="wb-btn-outline" data-testid="connectors-quick-clipboard-btn"
          @click="openQuickClipboardSync">
          从剪贴板快速粘贴同步
        </button>
        <button type="button" class="wb-btn-outline" :disabled="loading" data-testid="connectors-refresh-btn"
          @click="refreshAll">
          {{ loading ? '刷新中...' : '刷新状态' }}
        </button>
      </div>
    </div>

    <!-- Tab 1: 数据连接器与同步 -->
    <section v-if="activeTab === 'sources'" class="tab-panel">
      <div v-if="connectors.length === 0" class="wb-card onboarding-panel" data-testid="connectors-empty-state">
        <div class="onboarding-header">
          <h3>暂未配置在线文档或数据连接器</h3>
          <p>按表格权限选择接入方式；不确定参数时，粘贴链接即可自动识别。</p>
        </div>
        <div class="onboarding-cards">
          <article class="guide-card recommended">
            <div class="guide-badge-row">
              <span class="wb-chip ok">推荐</span>
              <span class="guide-tag">免管理员审批</span>
            </div>
            <h4>1. 腾讯文档扫码直连 (个人 / 企业版)</h4>
            <p>直接粘贴 saas.docs.qq.com 或 docs.qq.com 链接，打开内置浏览器微信/企业微信扫码即读。</p>
            <button type="button" class="wb-btn-primary" data-testid="quick-create-tencent-browser"
              @click="openCreateConnector('tencent_docs_browser')">
              配置扫码直连
            </button>
          </article>

          <article class="guide-card">
            <div class="guide-badge-row">
              <span class="wb-chip info">免配置</span>
              <span class="guide-tag">直接粘贴</span>
            </div>
            <h4>2. 剪贴板粘贴 / 本地 Excel</h4>
            <p>在网页打开表格后 Ctrl+A / Ctrl+C 复制，或导出本地 .xlsx/.csv 后直接预览与入库归档。</p>
            <div class="guide-btn-row">
              <button type="button" class="wb-btn-outline" data-testid="quick-start-clipboard"
                @click="openQuickClipboardSync">
                剪贴板立即粘贴
              </button>
              <button type="button" class="wb-btn-outline" @click="openCreateConnector('local_file_sync')">
                本地表格同步
              </button>
            </div>
          </article>

          <article class="guide-card">
            <div class="guide-badge-row">
              <span class="wb-chip">企业开发</span>
              <span class="guide-tag">AppID / Token</span>
            </div>
            <h4>3. 企业 OpenAPI / 飞书多维表格</h4>
            <p>已有企业自建应用 Client ID / Secret 或飞书 App Token 时，可配置 OAuth2 自动拉取同步。</p>
            <div class="guide-btn-row">
              <button type="button" class="wb-btn-outline" @click="openCreateConnector('tencent_docs_openapi')">
                腾讯 OpenAPI
              </button>
              <button type="button" class="wb-btn-outline" @click="openCreateConnector('feishu_bitable')">
                飞书多维表格
              </button>
            </div>
          </article>
        </div>
      </div>

      <div v-else class="sources-list-shell">
        <div v-if="schedulerStatus" class="wb-card scheduler-banner" data-testid="biobank-scheduler-banner">
          <div class="scheduler-info">
            <span class="wb-chip" :class="schedulerStatus.paused ? 'warn' : 'ok'">
              {{ schedulerStatus.paused ? '定期自动查询已暂停' : '后台定期远端检查运行中' }}
            </span>
            <span class="scheduler-meta-text">
              已启用定时同步：{{ schedulerStatus.scheduled_connectors.length }} 个
              <template v-if="schedulerStatus.active_connector_id">
                · 正在检测: {{ connectorNameMap.get(schedulerStatus.active_connector_id) ||
                  schedulerStatus.active_connector_id }}
              </template>
            </span>
          </div>
          <button type="button" class="wb-btn-outline" :disabled="togglingScheduler"
            data-testid="biobank-scheduler-toggle-btn" @click="toggleSchedulerPause">
            {{ schedulerStatus.paused ? '恢复定期查询' : '暂停定期查询' }}
          </button>
        </div>

        <div class="connector-grid">
          <article v-for="conn in connectors" :key="conn.id" class="wb-card connector-card">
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
              <div class="meta-item">
                <span class="meta-label">远端查新：</span>
                <span class="meta-val">{{ conn.last_checked_at ? formatTime(conn.last_checked_at) : '尚未查新' }}</span>
                <span class="wb-chip" :class="changeStatusChipClass(conn.last_change_status)"
                  :data-testid="`connector-change-status-${conn.id}`">
                  {{ formatChangeStatus(conn.last_change_status) }}
                </span>
              </div>
              <div v-if="conn.plugin_id !== 'clipboard_tabular'" class="meta-item auto-sync-row">
                <label class="auto-sync-toggle">
                  <input type="checkbox" :checked="Boolean(conn.auto_sync_enabled)"
                    :disabled="savingAutoSyncConnectorId === conn.id"
                    :data-testid="`connector-autosync-toggle-${conn.id}`"
                    @change="handleAutoSyncToggle(conn, $event)" />
                  <span>定期自动查询变更并同步</span>
                </label>
                <select class="wb-select interval-select" :value="conn.sync_interval_minutes || 30"
                  :disabled="savingAutoSyncConnectorId === conn.id"
                  :data-testid="`connector-autosync-interval-${conn.id}`"
                  @change="handleAutoSyncIntervalChange(conn, $event)">
                  <option :value="5">每 5 分钟</option>
                  <option :value="15">每 15 分钟</option>
                  <option :value="30">每 30 分钟</option>
                  <option :value="60">每 60 分钟</option>
                  <option :value="180">每 3 小时</option>
                  <option :value="360">每 6 小时</option>
                </select>
              </div>
              <div v-if="formatSecretHints(conn.masked_secrets).length > 0" class="meta-item">
                <span class="meta-label">已存密钥：</span>
                <span class="secret-hints">
                  <code v-for="[key, mask] in formatSecretHints(conn.masked_secrets)" :key="key" class="secret-chip">
            {{ key }}: {{ mask }}
          </code>
                </span>
              </div>
              <div v-if="conn.plugin_id === 'tencent_docs_browser'" class="meta-item">
                <span class="meta-label">扫码会话：</span>
                <span class="wb-chip"
                  :class="isBrowserLoginEffective(browserLoginStatusByConnectorId[conn.id]) ? 'ok' : 'warn'"
                  :data-testid="`connector-browser-login-chip-${conn.id}`">
                  {{ formatBrowserLoginBadge(browserLoginStatusByConnectorId[conn.id]) }}
                </span>
              </div>
              <div v-if="conn.last_error" class="meta-item error-hint">
                最近异常：{{ conn.last_error }}
              </div>
            </div>

            <div class="card-actions">
              <button v-if="conn.plugin_id === 'tencent_docs_browser'" type="button" class="wb-btn-outline"
                :disabled="browserLoginConnectorId === conn.id" :data-testid="`connector-browser-login-${conn.id}`"
                @click="launchBrowserLogin(conn)">
                {{ browserLoginConnectorId === conn.id ? '等待扫码...' : '打开浏览器扫码登录' }}
              </button>
              <button v-if="conn.plugin_id !== 'clipboard_tabular'" type="button" class="wb-btn-outline"
                :disabled="checkingConnectorId === conn.id" :data-testid="`connector-check-now-${conn.id}`"
                @click="checkConnectorNow(conn)">
                {{ checkingConnectorId === conn.id ? '查询同步中...' : '立即检查并同步' }}
              </button>
              <button
                v-if="conn.target_type === 'matching_assays' && (conn.plugin_id === 'tencent_docs_browser' || conn.plugin_id === 'local_file_sync')"
                type="button" class="wb-btn-outline" :disabled="pushingConnectorId === conn.id"
                :data-testid="`connector-push-matching-${conn.id}`" @click="pushMatchingToConnector(conn)">
                {{ pushingConnectorId === conn.id ? '推送中...' : '推送配型到在线表' }}
              </button>
              <button
                v-if="conn.target_type === 'strain_records' && conn.plugin_id === 'tencent_docs_browser'"
                type="button"
                class="wb-btn-outline"
                :disabled="pushingStrainConnectorId === conn.id"
                :data-testid="`connector-push-records-${conn.id}`"
                @click="pushStrainRecordsToConnector(conn)"
              >
                {{ pushingStrainConnectorId === conn.id ? '推送中...' : '推送台账变更到在线表' }}
              </button>
              <button type="button" class="wb-btn-outline" :disabled="testingConnectorId === conn.id"
                :data-testid="`connector-test-${conn.id}`" @click="testConnector(conn.id)">
                {{ testingConnectorId === conn.id ? '测试中...' : '测试连通' }}
              </button>
              <button type="button" class="wb-btn-primary" :data-testid="`connector-sync-${conn.id}`"
                @click="openSyncWizard(conn)">
                向导同步
              </button>
              <button type="button" class="wb-btn-outline" :data-testid="`connector-edit-${conn.id}`"
                @click="openEditConnector(conn)">
                编辑
              </button>
              <button type="button" class="wb-btn-outline danger" :data-testid="`connector-delete-${conn.id}`"
                @click="deleteConnector(conn)">
                删除
              </button>
            </div>
          </article>
        </div>
      </div>
    </section>

    <!-- Tab 2: 能力插件市场 -->
    <section v-else-if="activeTab === 'plugins'" class="tab-panel">
      <PluginCatalogPanel v-model:remote-catalog-url="remoteCatalogUrl"
        v-model:remote-catalog-items="remoteCatalogItems" :plugins="plugins" @refresh="loadPlugins" />
    </section>

    <!-- Tab 3: 同步历史与本地快照 -->
    <section v-else class="tab-panel">
      <div v-if="syncRuns.length === 0" class="wb-card empty-state">
        <h3>暂无同步记录</h3>
        <p>完成任意连接器的向导同步后，系统会自动将原始数据归档至本地快照目录，便于离线追溯。</p>
      </div>

      <div v-else class="wb-card runs-card">
        <div class="runs-toolbar">
          <span class="runs-summary" data-testid="sync-runs-count">共 {{ syncRuns.length }} 条同步记录</span>
          <div class="runs-toolbar-actions">
            <button type="button" class="wb-btn-outline" :disabled="cleaningRuns" data-testid="cleanup-keep-5-btn"
              @click="cleanupSyncRuns(5)">
              保留最近 5 条
            </button>
            <button type="button" class="wb-btn-outline danger" :disabled="cleaningRuns"
              data-testid="cleanup-all-runs-btn" @click="cleanupSyncRuns(0)">
              清空全部快照
            </button>
          </div>
        </div>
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
                    +{{ run.inserted_count }} / ~{{ run.updated_count }} / !{{ run.conflict_count }} / -{{
                      run.skipped_count
                    }}
                  </span>
                </td>
                <td>
                  <code class="path-code">{{ run.snapshot_rel_path || '-' }}</code>
                </td>
                <td>
                  <div class="run-row-actions">
                    <button type="button" class="wb-btn-outline" :disabled="!run.snapshot_rel_path"
                      :data-testid="`view-snapshot-${run.id}`" @click="openSnapshot(run)">
                      查看快照
                    </button>
                    <button type="button" class="wb-btn-outline danger" :disabled="cleaningRuns"
                      :data-testid="`delete-sync-run-${run.id}`" @click="deleteSyncRun(run)">
                      清理
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- 本地快照回看弹窗 -->
    <dialog ref="snapshotDialogRef" class="snapshot-dialog" closedby="any" aria-labelledby="snapshot-modal-title"
      @close="closeSnapshot">
      <div v-if="selectedSnapshot" class="snapshot-shell">
        <header class="wb-dialog-header">
          <div>
            <h3 id="snapshot-modal-title" class="snapshot-title">
              离线同步快照预览 ({{ snapshotMeta.runId }})
            </h3>
            <p class="snapshot-meta">
              来源: {{ snapshotMeta.sourceLabel }} · 时间: {{ formatTime(snapshotMeta.fetchedAt) }} · 路径: {{
                snapshotMeta.relPath }}
            </p>
          </div>
          <button type="button" class="wb-btn-outline" @click="closeSnapshot">关闭</button>
        </header>
        <div class="wb-dialog-body">
          <div v-if="snapshotTable.headers.length === 0" class="empty-snapshot">
            快照中没有可显示的表格数据。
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
    <ConnectorConfigModal :open="configModalOpen" :plugins="plugins" :connector="editingConnector"
      :preset-plugin-id="presetPluginId" :preset-target-type="presetTargetType" @close="closeConfigModal"
      @saved="handleConnectorSaved" />

    <!-- 远程扫码登录（局域网客户端展示二维码） -->
    <RemoteLoginQrModal
      :open="Boolean(remoteLoginConnector)"
      :connector-id="remoteLoginConnector?.id || ''"
      :connector-name="remoteLoginConnector?.name || ''"
      :doc-url="remoteLoginConnector?.docUrl || ''"
      @close="closeRemoteLogin"
      @success="refreshAllBrowserStatuses"
    />

    <!-- 向导同步抽屉 -->
    <SyncPreviewDrawer :open="Boolean(syncTargetConnector)" :connector="syncTargetConnector" :panels="matchingPanels"
      @close="closeSyncWizard" @committed="handleSyncCommitted" />
  </div>
</template>

<style scoped>
.connectors-workspace {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: 100%;
  min-height: 0;
  padding: 16px 20px 24px;
  box-sizing: border-box;
  overflow-y: auto;
}

.connectors-toolbar {
  flex-direction: row;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
}

.toolbar-tabs {
  border-bottom: none;
  padding-bottom: 0;
}

.top-bar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.tab-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.onboarding-panel {
  padding: 20px;
  gap: 16px;
}

.onboarding-header h3 {
  margin: 0;
  font-size: 1rem;
  color: #0f172a;
}

.onboarding-header p {
  margin: 4px 0 0;
  font-size: 0.83rem;
  color: #64748b;
}

.onboarding-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}

.guide-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #f8fafc;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.guide-card.recommended {
  border-color: #93c5fd;
  background: #eff6ff;
}

.guide-badge-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.guide-tag {
  font-size: 0.74rem;
  color: #64748b;
}

.guide-card h4 {
  margin: 0;
  font-size: 0.9rem;
  color: #0f172a;
}

.guide-card p {
  margin: 0;
  font-size: 0.8rem;
  color: #475569;
  line-height: 1.5;
  flex: 1;
}

.guide-btn-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.empty-state {
  align-items: center;
  text-align: center;
  padding: 28px 20px;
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

.sources-list-shell {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.scheduler-banner {
  flex-direction: row;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
}

.scheduler-info {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.scheduler-meta-text {
  font-size: 0.8rem;
  color: #475569;
}

.auto-sync-row {
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  background: #f8fafc;
}

.auto-sync-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  color: #334155;
  cursor: pointer;
}

.interval-select {
  width: auto;
  min-width: 104px;
  padding: 3px 8px;
  font-size: 0.76rem;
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

.runs-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid #f1f5f9;
  background: #f8fafc;
}

.runs-summary {
  font-size: 0.8rem;
  color: #475569;
  font-weight: 600;
}

.runs-toolbar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.run-row-actions {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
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
