<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { getBridge } from '../../bridge'
import type {
  FrontendBuildResult,
  FrontendBuildStatus,
  LocalStorageInfo,
} from '../../bridge/domains/settingsAndStrain'
import { useAppStore } from '../../stores/app'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import { createLogger } from '../../utils/logger'
import HeadlessBrowserPanel from './HeadlessBrowserPanel.vue'

const logger = createLogger('SystemParamsPanel')

interface LanShareInfo {
  enabled?: boolean
  ip?: string
  port?: number | string
}

const appStore = useAppStore()
const confirmDialog = useConfirmDialog()
const lanEnabled = ref(false)
const lanShareInfo = ref<LanShareInfo | null>(null)
const buildStatus = ref<FrontendBuildStatus | null>(null)
const buildResult = ref<FrontendBuildResult | null>(null)
const building = ref(false)
const storageInfo = ref<LocalStorageInfo | null>(null)
const storageLoading = ref(false)

/** 当前页面实际加载的前端入口（用于确认重启后是否换成了新构建） */
const loadedBundle = computed(() => {
  if (typeof document === 'undefined') return ''
  const script = document.querySelector('script[type="module"][src]') as HTMLScriptElement | null
  const src = script?.src || ''
  const match = src.match(/assets\/index-[A-Za-z0-9_-]+\.js/)
  return match?.[0] ?? src
})

const isRemoteClient = computed(() => {
  if (typeof window === 'undefined') return false
  const host = (window.location.hostname || '').toLowerCase().replace(/^\[|\]$/g, '')
  return Boolean(host) && !['127.0.0.1', 'localhost', '::1', '0.0.0.0'].includes(host)
})

async function loadStorageInfo() {
  storageLoading.value = true
  try {
    storageInfo.value = await getBridge().get_storage_info()
  } catch (err) {
    logger.warn('读取本地存储诊断信息失败', err)
    storageInfo.value = null
  } finally {
    storageLoading.value = false
  }
}

async function loadLanShareInfo() {
  const result = await getBridge().get_lan_share_info()
  if (result) {
    lanEnabled.value = Boolean(result.enabled)
    lanShareInfo.value = result
  }
}

async function loadBuildStatus() {
  try {
    buildStatus.value = await getBridge().get_frontend_build_status()
  } catch (err) {
    logger.warn('读取前端构建状态失败', err)
    buildStatus.value = null
  }
}

async function rebuildFrontend() {
  if (isRemoteClient.value) {
    appStore.showNotification('仅允许在本机桌面端或本机浏览器触发前端重建', 'warning')
    return
  }
  const confirmed = await confirmDialog.confirm({
    title: '重新构建前端',
    message:
      '将执行 npm run build（约 20–60 秒），完成后局域网访问刷新页面即可看到最新界面。构建期间请勿关闭应用。',
    confirmText: '开始构建',
    cancelText: '取消',
  })
  if (!confirmed) return
  building.value = true
  buildResult.value = null
  try {
    const res = await getBridge().rebuild_frontend()
    buildResult.value = res
    if (res?.success) {
      appStore.showNotification(res.message || '前端构建完成', 'success')
    } else {
      appStore.showNotification(res?.error || '前端构建失败', 'error')
    }
    await loadBuildStatus()
  } catch (err) {
    const msg = err instanceof Error ? err.message : '前端构建请求失败'
    logger.error('触发前端重建异常', err)
    buildResult.value = { success: false, error: msg }
    appStore.showNotification(msg, 'error')
  } finally {
    building.value = false
  }
}

async function saveLanSettings() {
  const result = await getBridge().save_lan_share_settings(lanEnabled.value)
  if (result.success) appStore.showNotification('系统参数已同步保存', 'success')
}

async function copyToClipboard(text: string) {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text)
    } else {
      const textarea = document.createElement('textarea')
      textarea.value = text
      textarea.style.position = 'fixed'
      textarea.style.opacity = '0'
      document.body.appendChild(textarea)
      textarea.select()
      const ok = document.execCommand('copy')
      document.body.removeChild(textarea)
      if (!ok) throw new Error('浏览器不支持自动复制')
    }
    appStore.showNotification('访问链接已复制', 'success')
  } catch (err) {
    logger.warn('复制访问链接失败', err)
    appStore.showNotification('复制失败，请手动选中链接复制', 'warning')
  }
}

onMounted(() => {
  void loadLanShareInfo()
  void loadBuildStatus()
  void loadStorageInfo()
})
</script>

<template>
  <div class="panel">
    <header class="panel-header">
      <h2>系统参数 & 环境配置</h2>
      <p class="desc">管理运行环境与局域网共享设置。</p>
    </header>

    <div class="p-card">
      <h3>局域网服务共享</h3>
      <p class="desc-sm">开启后，同一局域网内的其他设备可通过浏览器访问。</p>
      
      <div class="lan-control-row">
        <label class="p-toggle">
           <span class="label">启用局域网共享服务</span>
           <div class="toggle-container">
             <input type="checkbox" v-model="lanEnabled">
             <span class="p-slider"></span>
           </div>
        </label>
      </div>

      <div v-if="lanEnabled && lanShareInfo" class="lan-details mt-24">
        <div class="detail-item">
          <label>当前专用访问地址</label>
          <div class="url-box">
            <code>http://{{ lanShareInfo.ip }}:{{ lanShareInfo.port }}</code>
            <button type="button" class="p-btn p-btn-primary btn-sm" @click="copyToClipboard(`http://${lanShareInfo.ip}:${lanShareInfo.port}`)">复制</button>
          </div>
        </div>
      </div>

      <div class="footer-actions mt-24" style="text-align: right;">
        <button type="button" class="p-btn p-btn-primary" @click="saveLanSettings">应用系统更改</button>
      </div>
    </div>

    <div class="p-card">
      <h3>前端构建更新</h3>
      <p class="desc-sm">
        界面改动后在这里重建前端静态包；完成后局域网访问刷新页面即可看到最新界面（当前访问地址即上方专用地址）。
      </p>

      <div class="build-meta mt-24">
        <div class="meta-row">
          <span class="meta-label">当前页面加载</span>
          <code class="meta-code">{{ loadedBundle || '未知' }}</code>
        </div>
        <div class="meta-row">
          <span class="meta-label">当前入口文件</span>
          <code class="meta-code">{{ buildStatus?.asset_hash || '未检测到' }}</code>
        </div>
        <div class="meta-row">
          <span class="meta-label">构建时间</span>
          <span class="meta-value">{{ buildStatus?.index_mtime || '—' }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-label">静态目录</span>
          <code class="meta-code path">{{ buildStatus?.dist_dir || '未找到' }}</code>
        </div>
      </div>

      <p v-if="isRemoteClient" class="build-warning">
        当前为局域网远程访问，重建前端仅允许在本机桌面端或本机浏览器执行。
      </p>
      <p v-else-if="buildStatus && !buildStatus.build_available" class="build-warning">
        当前运行目录不含前端源码（安装包运行），无法在本机重建；请在开发仓库构建后重新打包安装。
      </p>

      <div class="footer-actions mt-24" style="text-align: right;">
        <button
          type="button"
          class="p-btn p-btn-primary"
          :disabled="building || isRemoteClient || !buildStatus?.build_available"
          @click="rebuildFrontend"
        >
          {{ building ? '构建中…' : '重新构建前端' }}
        </button>
      </div>

      <p v-if="building" class="build-hint">正在执行 npm run build，请勿关闭应用…</p>
      <p v-if="buildResult?.error" class="build-warning">{{ buildResult.error }}</p>
      <pre v-if="buildResult?.log" class="build-log">{{ buildResult.log }}</pre>
    </div>

    <div class="p-card">
      <h3>本地数据存储</h3>
      <p class="desc-sm">
        用于核对读数实际写入的数据库文件。提交整板读数后，「带板溯源测定」条数应随之增加；重启后若仍为 0，说明应用写入的不是这个库。
      </p>

      <div class="build-meta mt-24">
        <div class="meta-row">
          <span class="meta-label">数据库文件</span>
          <code class="meta-code path">{{ storageInfo?.db_path || '未获取' }}</code>
        </div>
        <div class="meta-row">
          <span class="meta-label">面板 / 实验板</span>
          <span class="meta-value">{{ storageInfo?.panels ?? '—' }} / {{ storageInfo?.plates ?? '—' }}</span>
        </div>
        <div class="meta-row">
          <span class="meta-label">测定记录</span>
          <span class="meta-value">
            {{ storageInfo?.assays_total ?? '—' }} 条（带板溯源 {{ storageInfo?.assays_with_plate ?? '—' }} 条）
          </span>
        </div>
        <div class="meta-row">
          <span class="meta-label">最后更新</span>
          <span class="meta-value">{{ storageInfo?.last_assay_updated_at || '—' }}</span>
        </div>
      </div>

      <p v-if="storageInfo?.error" class="build-warning">{{ storageInfo.error }}</p>

      <div class="footer-actions mt-24" style="text-align: right;">
        <button type="button" class="p-btn" :disabled="storageLoading" @click="loadStorageInfo">
          {{ storageLoading ? '读取中…' : '刷新存储信息' }}
        </button>
      </div>
    </div>

    <HeadlessBrowserPanel />
  </div>
</template>

<style scoped>
.lan-control-row {
  background: #f8fafc;
  padding: 16px 20px;
  border-radius: 12px;
  border: 1px solid #e2e8f0;
}

.p-toggle {
  display: flex;
  justify-content: space-between;
  align-items: center;
  cursor: pointer;
}
.p-toggle .label { font-weight: 700; color: #334155; }

.toggle-container {
  position: relative;
  display: inline-block;
  width: 50px;
  height: 26px;
}
.toggle-container input { opacity: 0; width: 0; height: 0; }
.p-slider {
  position: absolute; cursor: pointer; top: 0; left: 0; right: 0; bottom: 0;
  background-color: #cbd5e1; transition: .4s; border-radius: 34px;
}
.p-slider:before {
  position: absolute; content: ""; height: 20px; width: 20px; left: 3px; bottom: 3px;
  background-color: white; transition: .4s; border-radius: 50%;
}
input:checked + .p-slider { background-color: #3b82f6; }
input:checked + .p-slider:before { transform: translateX(24px); }

.detail-item label { font-size: 0.75rem; color: #94a3b8; font-weight: 700; margin-bottom: 8px; display: block; }
.url-box { display: flex; gap: 8px; }
.url-box code { 
  flex: 1; background: #fff; padding: 10px 14px; border: 1px solid #e2e8f0; 
  border-radius: 8px; font-family: monospace; color: #2563eb; font-weight: 700;
}
.btn-sm { height: 38px; }
.mt-24 { margin-top: 24px; }

.build-meta {
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 16px;
}

.meta-row {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 0.8rem;
}

.meta-label {
  width: 96px;
  flex-shrink: 0;
  color: #94a3b8;
  font-weight: 700;
}

.meta-code {
  font-family: monospace;
  color: #2563eb;
  font-weight: 600;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 2px 8px;
}

.meta-code.path {
  color: #475569;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.meta-value {
  color: #334155;
}

.build-warning {
  margin-top: 10px;
  font-size: 0.78rem;
  color: #b45309;
}

.build-hint {
  margin-top: 10px;
  font-size: 0.78rem;
  color: #2563eb;
}

.build-log {
  margin-top: 12px;
  max-height: 220px;
  overflow: auto;
  background: #0f172a;
  color: #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  font-size: 0.72rem;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
