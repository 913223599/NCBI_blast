<script setup lang="ts">
/**
 * PluginCatalogPanel - 数据源能力插件市场与扩展管理面板
 * 支持内置/外部插件启停、白名单依赖安装、外部插件卸载、本地 ZIP 安全导入及远程清单 SHA-256 校验安装。
 */
import { ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import { BioEmptyState } from '../../../../../components/ui'
import type {
  BiobankPluginItem,
  RemoteCatalogPluginEntry,
} from '../../../../../bridge/domains/biobankConnectors'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { useAppStore } from '../../../../../stores/app'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import { hasBridgeError } from '../composables/useConnectorsWorkspace'

const props = defineProps<{
  plugins: BiobankPluginItem[]
  remoteCatalogUrl: string
  remoteCatalogItems: RemoteCatalogPluginEntry[]
}>()

const emit = defineEmits<{
  (e: 'update:remoteCatalogUrl', url: string): void
  (e: 'update:remoteCatalogItems', items: RemoteCatalogPluginEntry[]): void
  (e: 'refresh'): void
}>()

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()

const zipInputRef = ref<HTMLInputElement | null>(null)
const catalogUrlDraft = ref(props.remoteCatalogUrl)
const catalogLoading = ref(false)
const busyPluginId = ref('')
const zipUploading = ref(false)

watch(
  () => props.remoteCatalogUrl,
  (val) => {
    if (val !== catalogUrlDraft.value) {
      catalogUrlDraft.value = val
    }
  }
)

function authTypeLabel(authType: string): string {
  if (authType === 'oauth2') return 'OAuth2 授权'
  if (authType === 'app_secret') return '应用密钥'
  if (authType === 'local') return '本地路径'
  return '免认证'
}

function sourceKindLabel(sourceKind: string): string {
  if (sourceKind === 'local_zip') return '本地 ZIP 扩展'
  if (sourceKind === 'remote_url') return '远程清单安装'
  return '系统内置'
}

async function handleTogglePlugin(plugin: BiobankPluginItem): Promise<void> {
  busyPluginId.value = plugin.plugin_id
  try {
    const nextEnabled = !plugin.enabled
    const res = await getBridge().toggleBiobankPlugin(plugin.plugin_id, nextEnabled)
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`切换插件状态失败: ${err}`, 'error')
      return
    }
    appStore.showNotification(
      `已${nextEnabled ? '启用' : '停用'}插件「${plugin.manifest.name}」`,
      'success'
    )
    emit('refresh')
  } finally {
    busyPluginId.value = ''
  }
}

async function handleInstallDeps(plugin: BiobankPluginItem): Promise<void> {
  busyPluginId.value = plugin.plugin_id
  try {
    const res = await getBridge().installBiobankPluginDeps(plugin.plugin_id)
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`安装依赖失败: ${err}`, 'error')
      return
    }
    appStore.showNotification(
      res.message || `已为「${plugin.manifest.name}」安装缺失依赖`,
      'success'
    )
    emit('refresh')
  } finally {
    busyPluginId.value = ''
  }
}

async function handleUninstallPlugin(plugin: BiobankPluginItem): Promise<void> {
  const ok = await confirmDialog.confirm({
    title: '卸载外部插件',
    message: `确定卸载外部插件「${plugin.manifest.name}」(${plugin.plugin_id}) 吗？`,
    confirmText: '确认卸载',
    danger: true,
  })
  if (!ok) return

  busyPluginId.value = plugin.plugin_id
  try {
    const res = await getBridge().uninstallBiobankPlugin(plugin.plugin_id)
    const err = hasBridgeError(res)
    if (err) {
      appStore.showNotification(`卸载插件失败: ${err}`, 'error')
      return
    }
    appStore.showNotification(`已卸载插件「${plugin.manifest.name}」`, 'success')
    emit('refresh')
  } finally {
    busyPluginId.value = ''
  }
}

function triggerZipPicker(): void {
  zipInputRef.value?.click()
}

async function handleZipSelected(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return

  zipUploading.value = true
  try {
    const res = await getBridge().installBiobankPluginZip(file)
    const err = hasBridgeError(res)
    if (err || !res.plugin) {
      appStore.showNotification(`导入 ZIP 插件失败: ${err || '包格式校验未通过'}`, 'error')
      return
    }
    appStore.showNotification(
      `已安全导入插件「${res.plugin.manifest.name}」（默认待手动启用）`,
      'success'
    )
    emit('refresh')
  } finally {
    zipUploading.value = false
    input.value = ''
  }
}

async function handleFetchRemoteCatalog(): Promise<void> {
  const url = catalogUrlDraft.value.trim()
  if (!url) {
    appStore.showNotification('请输入远程插件清单 URL (https://...)', 'warning')
    return
  }
  emit('update:remoteCatalogUrl', url)
  catalogLoading.value = true
  try {
    const res = await getBridge().fetchRemotePluginCatalog(url)
    const err = hasBridgeError(res)
    if (err || !res.catalog) {
      appStore.showNotification(`拉取远程清单失败: ${err || '无效的清单响应'}`, 'error')
      return
    }
    const entries = Array.isArray(res.catalog.plugins) ? res.catalog.plugins : []
    emit('update:remoteCatalogItems', entries)
    appStore.showNotification(`已拉取远程清单，共发现 ${entries.length} 个可用插件`, 'success')
  } finally {
    catalogLoading.value = false
  }
}

function handleCatalogUrlKeydown(event: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(event)) return
  event.preventDefault()
  void handleFetchRemoteCatalog()
}

async function handleInstallRemote(entry: RemoteCatalogPluginEntry): Promise<void> {
  const url = catalogUrlDraft.value.trim() || props.remoteCatalogUrl.trim()
  if (!url) {
    appStore.showNotification('缺少远程清单 URL，请重新拉取清单', 'warning')
    return
  }
  busyPluginId.value = entry.plugin_id
  try {
    const res = await getBridge().installRemoteBiobankPlugin(url, entry.plugin_id)
    const err = hasBridgeError(res)
    if (err || !res.plugin) {
      appStore.showNotification(`SHA-256 校验安装失败: ${err || '安装失败'}`, 'error')
      return
    }
    appStore.showNotification(
      `已通过 SHA-256 校验并安装「${res.plugin.manifest.name}」（请按需启用）`,
      'success'
    )
    emit('refresh')
  } finally {
    busyPluginId.value = ''
  }
}
</script>

<template>
  <div class="plugin-catalog-panel">
    <!-- 已安装插件列表 -->
    <section class="wb-card installed-zone">
      <div class="section-header">
        <div>
          <h3 class="section-title">已安装插件</h3>
          <p class="section-desc">按需启用或停用插件，并可补充安装缺失的可选依赖。</p>
        </div>
        <span class="wb-chip">{{ plugins.length }} 个插件</span>
      </div>

      <BioEmptyState
        v-if="plugins.length === 0"
        title="暂无已安装的插件模块"
        description="请刷新状态或从下方导入扩展插件。"
        :compact="true"
        icon="inbox"
      />

      <div v-else class="plugin-grid">
        <article
          v-for="plugin in plugins"
          :key="plugin.plugin_id"
          class="wb-card plugin-card"
          :class="{ disabled: !plugin.enabled }"
        >
          <div class="plugin-top">
            <div>
              <h4 class="plugin-name">{{ plugin.manifest.name }}</h4>
              <code class="plugin-id">{{ plugin.plugin_id }} · v{{ plugin.manifest.version }}</code>
            </div>
            <span class="wb-chip" :class="plugin.enabled ? 'ok' : ''">
              {{ plugin.enabled ? '已启用' : '已停用' }}
            </span>
          </div>

          <p class="plugin-desc">{{ plugin.manifest.description || '暂无插件说明' }}</p>

          <div class="badge-row">
            <span class="wb-chip info">{{ authTypeLabel(plugin.manifest.auth_type) }}</span>
            <span class="wb-chip">{{ sourceKindLabel(plugin.source_kind) }}</span>
            <span v-for="cap in plugin.manifest.capabilities" :key="cap" class="wb-chip">
              {{ cap }}
            </span>
          </div>

          <div v-if="plugin.missing_dependencies.length > 0" class="missing-deps-box">
            <span class="missing-deps-text">
              缺失可选依赖：{{ plugin.missing_dependencies.join(', ') }}
            </span>
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="busyPluginId === plugin.plugin_id"
              :data-testid="`plugin-deps-${plugin.plugin_id}`"
              @click="handleInstallDeps(plugin)"
            >
              安装缺失依赖
            </button>
          </div>

          <div class="plugin-actions">
            <button
              type="button"
              class="wb-btn-outline"
              :disabled="busyPluginId === plugin.plugin_id"
              :data-testid="`plugin-toggle-${plugin.plugin_id}`"
              @click="handleTogglePlugin(plugin)"
            >
              {{ plugin.enabled ? '停用插件' : '启用插件' }}
            </button>
            <button
              v-if="plugin.source_kind !== 'builtin'"
              type="button"
              class="wb-btn-outline danger"
              :disabled="busyPluginId === plugin.plugin_id"
              :data-testid="`plugin-uninstall-${plugin.plugin_id}`"
              @click="handleUninstallPlugin(plugin)"
            >
              卸载
            </button>
          </div>
        </article>
      </div>
    </section>

    <!-- 扩展插件获取区 -->
    <section class="wb-card extension-zone">
      <div class="section-header">
        <div>
          <h3 class="section-title">扩展插件获取区</h3>
          <p class="section-desc">
            支持导入本地插件压缩包（.zip），或从可信 HTTPS 清单经 SHA-256 校验安装。
          </p>
        </div>
      </div>

      <div class="acquisition-grid">
        <div class="wb-surface-muted import-box">
          <h4 class="sub-title">本地离线插件包 (.zip)</h4>
          <p class="sub-desc">上传包含 manifest.json 的扩展插件压缩包，导入后默认处于待启用状态。</p>
          <input
            ref="zipInputRef"
            type="file"
            accept=".zip"
            class="hidden-file-input"
            data-testid="plugin-zip-input"
            @change="handleZipSelected"
          />
          <button
            type="button"
            class="wb-btn-outline"
            :disabled="zipUploading"
            data-testid="plugin-zip-btn"
            @click="triggerZipPicker"
          >
            {{ zipUploading ? '正在校验并导入...' : '导入本地扩展插件 (.zip)' }}
          </button>
        </div>

        <div class="wb-surface-muted remote-box">
          <h4 class="sub-title">自定义远程插件清单 URL</h4>
          <p class="sub-desc">输入符合规范的 HTTPS 清单地址并拉取可用插件目录。</p>
          <div class="remote-url-row">
            <label for="remote-catalog-url-input" class="sr-only">远程插件清单 URL</label>
            <input
              id="remote-catalog-url-input"
              v-model="catalogUrlDraft"
              type="url"
              class="wb-input remote-url-input"
              placeholder="https://example.org/biobank-plugins/catalog.json"
              data-testid="remote-catalog-url-input"
              @update:model-value="emit('update:remoteCatalogUrl', $event)"
              @keydown="handleCatalogUrlKeydown"
            />
            <button
              type="button"
              class="wb-btn-primary"
              :disabled="catalogLoading"
              data-testid="fetch-remote-catalog-btn"
              @click="handleFetchRemoteCatalog"
            >
              {{ catalogLoading ? '拉取中...' : '拉取远程清单' }}
            </button>
          </div>
        </div>
      </div>

      <div v-if="remoteCatalogItems.length > 0" class="remote-list">
        <div
          v-for="entry in remoteCatalogItems"
          :key="entry.plugin_id"
          class="remote-item"
        >
          <div class="remote-item-info">
            <div class="remote-item-title">
              <strong>{{ entry.name }}</strong>
              <span class="wb-chip">v{{ entry.version }}</span>
              <code class="sha-tag">SHA-256: {{ entry.sha256.slice(0, 12) }}</code>
            </div>
            <p class="sub-desc">{{ entry.description }}</p>
            <p v-if="entry.dependencies && entry.dependencies.length > 0" class="deps-hint">
              声明依赖：{{ entry.dependencies.join(', ') }}
            </p>
          </div>
          <button
            type="button"
            class="wb-btn-outline"
            :disabled="busyPluginId === entry.plugin_id"
            :data-testid="`install-remote-${entry.plugin_id}`"
            @click="handleInstallRemote(entry)"
          >
            SHA-256 校验安装
          </button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.plugin-catalog-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.installed-zone,
.extension-zone {
  padding: 18px 20px;
  gap: 14px;
}

.section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.section-title {
  margin: 0;
  font-size: 0.96rem;
  font-weight: 700;
  color: #0f172a;
}

.section-desc {
  margin: 4px 0 0;
  font-size: 0.79rem;
  color: #64748b;
}

.empty-box {
  padding: 24px;
  border: 1px dashed #cbd5e1;
  border-radius: 10px;
  text-align: center;
  color: #64748b;
  font-size: 0.84rem;
}

.plugin-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 16px;
}

.plugin-card {
  padding: 16px;
  background: #f8fafc;
}

.plugin-card.disabled {
  opacity: 0.78;
  background: #f8fafc;
}

.plugin-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}

.plugin-name {
  margin: 0;
  font-size: 0.92rem;
  font-weight: 700;
  color: #0f172a;
}

.plugin-id {
  font-size: 0.72rem;
  color: #64748b;
}

.plugin-desc {
  margin: 0;
  font-size: 0.8rem;
  color: #475569;
  line-height: 1.45;
}

.badge-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.missing-deps-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fef2f2;
  border: 1px solid #fecaca;
}

.missing-deps-text {
  font-size: 0.76rem;
  color: #b91c1c;
  font-weight: 600;
}

.plugin-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: auto;
  padding-top: 6px;
}

.acquisition-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 12px;
}

.import-box,
.remote-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sub-title {
  margin: 0;
  font-size: 0.84rem;
  font-weight: 700;
  color: #1e293b;
}

.sub-desc {
  margin: 0;
  font-size: 0.77rem;
  color: #64748b;
}

.hidden-file-input {
  display: none;
}

.remote-url-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.remote-url-input {
  flex: 1;
  min-width: 180px;
}

.remote-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-top: 1px solid #e2e8f0;
  padding-top: 12px;
}

.remote-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.remote-item-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.85rem;
}

.sha-tag {
  font-size: 0.72rem;
  color: #475569;
  background: #e2e8f0;
  padding: 2px 6px;
  border-radius: 4px;
}

.deps-hint {
  margin: 4px 0 0;
  font-size: 0.74rem;
  color: #475569;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
}
</style>
