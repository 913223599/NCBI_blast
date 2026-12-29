<script setup lang="ts">
/**
 * SpadesUpdateCard.vue - SPAdes 拼接引擎版本追踪与在线升级卡片
 *
 * 单一职责：
 * 1. 展示当前本机/托管 SPAdes 版本、来源与运行模式；
 * 2. 查询 GitHub ablab/spades 最新 Release 并比对更新日志；
 * 3. 触发后台安全下载与原子切换，轮询实时进度与日志控制台。
 */
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { apiGet, apiPost } from '../../bridge/electron-bridge'
import { useAppStore } from '../../stores/app'
import { createLogger } from '../../utils/logger'

const logger = createLogger('SpadesUpdateCard')
const appStore = useAppStore()

interface SpadesStatusInfo {
  installed: boolean
  ready: boolean
  version: string
  source: string
  executable_path?: string
  exec_mode: string
  wsl_available?: boolean
  platform?: string
  arch?: string
  recommended_version: string
  supports_frugal?: boolean
  managed_dir?: string
  managed_version?: string
  managed_installed_at?: string
  releases_url?: string
  error?: string | null
  hint?: string
  upgrade_running?: boolean
}

interface SpadesCheckResult {
  checked: boolean
  has_update: boolean
  needs_install: boolean
  latest_version: string
  latest_tag: string
  release_name: string
  published_at: string
  html_url: string
  release_notes: string[]
  asset_name: string
  asset_size_bytes: number
  asset_available: boolean
  error: string | null
}

interface SpadesUpgradeProgress {
  running: boolean
  status: string
  progress: number
  stage: string
  target_version?: string
  installed_version?: string
  logs: string[]
  error: string | null
}

const statusInfo = ref<SpadesStatusInfo | null>(null)
const isLoadingStatus = ref(false)
const isChecking = ref(false)
const isUpgrading = ref(false)

const checkResult = ref<SpadesCheckResult>({
  checked: false,
  has_update: false,
  needs_install: false,
  latest_version: '',
  latest_tag: '',
  release_name: '',
  published_at: '',
  html_url: '',
  release_notes: [],
  asset_name: '',
  asset_size_bytes: 0,
  asset_available: false,
  error: null,
})

const upgradeProgress = ref<SpadesUpgradeProgress>({
  running: false,
  status: 'idle',
  progress: 0,
  stage: '',
  logs: [],
  error: null,
})

let pollTimer: ReturnType<typeof setInterval> | null = null

const sourceLabel = computed(() => {
  const src = statusInfo.value?.source || 'none'
  switch (src) {
    case 'managed':
      return '项目托管运行时'
    case 'env':
      return '环境变量覆写'
    case 'config':
      return '配置文件指定'
    case 'system':
      return '系统原生 PATH'
    case 'wsl':
      return 'WSL 系统预装'
    default:
      return '未安装'
  }
})

const execModeLabel = computed(() => {
  const mode = statusInfo.value?.exec_mode || 'none'
  if (mode === 'wsl') return 'WSL2 Linux 运行'
  if (mode === 'native') return '本地原生运行'
  if (mode === 'wsl_missing') return '缺少 WSL2 环境'
  return '待安装'
})

function formatMb(bytes: number): string {
  if (!bytes || bytes <= 0) return '--'
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function stopPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function loadStatus() {
  isLoadingStatus.value = true
  try {
    const res = await apiGet<SpadesStatusInfo>('/api/settings/update/spades/status')
    if (res && typeof res === 'object') {
      statusInfo.value = res
      if (res.upgrade_running) {
        isUpgrading.value = true
        startPolling()
      }
    }
  } catch (err) {
    logger.error('获取 SPAdes 状态失败:', err)
  } finally {
    isLoadingStatus.value = false
  }
}

async function handleCheckRelease() {
  if (isChecking.value || isUpgrading.value) return
  isChecking.value = true
  checkResult.value.error = null
  try {
    const res = await apiGet<SpadesCheckResult & { current_info?: SpadesStatusInfo }>(
      '/api/settings/update/spades/check'
    )
    if (res && typeof res === 'object') {
      if (res.current_info) {
        statusInfo.value = res.current_info
      }
      checkResult.value = {
        checked: true,
        has_update: Boolean(res.has_update),
        needs_install: Boolean(res.needs_install),
        latest_version: res.latest_version || '',
        latest_tag: res.latest_tag || '',
        release_name: res.release_name || '',
        published_at: res.published_at || '',
        html_url: res.html_url || '',
        release_notes: Array.isArray(res.release_notes) ? res.release_notes : [],
        asset_name: res.asset_name || '',
        asset_size_bytes: Number(res.asset_size_bytes || 0),
        asset_available: Boolean(res.asset_available),
        error: res.error || null,
      }
      if (res.error) {
        appStore.showNotification(res.error, 'warning')
      } else if (res.has_update) {
        appStore.showNotification(`发现 SPAdes ${res.latest_tag || res.latest_version} 可安装/升级`, 'info')
      } else {
        appStore.showNotification(`SPAdes 已是最新版本 (v${res.latest_version})`, 'success')
      }
    }
  } catch (err: unknown) {
    const msg = err instanceof Error ? err.message : String(err)
    checkResult.value.checked = true
    checkResult.value.error = msg
    appStore.showNotification('检查 SPAdes 更新异常', 'error')
  } finally {
    isChecking.value = false
  }
}

async function pollProgressOnce() {
  try {
    const res = await apiGet<{ progress?: SpadesUpgradeProgress; current_info?: SpadesStatusInfo }>(
      '/api/settings/update/spades/progress'
    )
    const prog = res?.progress
    if (prog) {
      upgradeProgress.value = {
        running: Boolean(prog.running),
        status: prog.status || 'idle',
        progress: Number(prog.progress || 0),
        stage: prog.stage || '',
        target_version: prog.target_version,
        installed_version: prog.installed_version,
        logs: Array.isArray(prog.logs) ? prog.logs : [],
        error: prog.error || null,
      }
      if (!prog.running) {
        stopPolling()
        isUpgrading.value = false
        await loadStatus()
        if (prog.status === 'completed') {
          checkResult.value.has_update = false
          appStore.showNotification(
            `SPAdes v${prog.installed_version || statusInfo.value?.version || ''} 已安装就绪，可在基因组拼接页直接选用`,
            'success'
          )
        } else if (prog.status === 'failed') {
          appStore.showNotification(prog.error || 'SPAdes 安装/升级失败', 'error')
        }
      }
    }
  } catch (err) {
    logger.warn('轮询 SPAdes 升级进度失败:', err)
  }
}

function startPolling() {
  stopPolling()
  pollTimer = setInterval(() => {
    void pollProgressOnce()
  }, 1000)
}

async function handleUpgrade(targetVersion?: string) {
  if (isUpgrading.value) return
  isUpgrading.value = true
  upgradeProgress.value = {
    running: true,
    status: 'running',
    progress: 2,
    stage: '正在启动 SPAdes 下载与安装任务...',
    logs: ['正在请求后端启动 SPAdes 在线安装/升级任务...'],
    error: null,
  }
  try {
    const body: { target_version?: string } = {}
    const ver = targetVersion || checkResult.value.latest_version || statusInfo.value?.recommended_version
    if (ver) {
      body.target_version = ver
    }
    const res = await apiPost<{ started?: boolean; already_running?: boolean; progress?: SpadesUpgradeProgress }>(
      '/api/settings/update/spades/upgrade',
      body
    )
    if (res?.progress) {
      upgradeProgress.value = {
        running: Boolean(res.progress.running),
        status: res.progress.status || 'running',
        progress: Number(res.progress.progress || 2),
        stage: res.progress.stage || '正在下载 SPAdes 发行包...',
        logs: Array.isArray(res.progress.logs) ? res.progress.logs : [],
        error: res.progress.error || null,
      }
    }
    startPolling()
  } catch (err: unknown) {
    isUpgrading.value = false
    const msg = err instanceof Error ? err.message : String(err)
    upgradeProgress.value.running = false
    upgradeProgress.value.status = 'failed'
    upgradeProgress.value.error = msg
    upgradeProgress.value.logs.push(`[异常] ${msg}`)
    appStore.showNotification(`启动 SPAdes 升级失败: ${msg}`, 'error')
  }
}

function openSpadesReleases() {
  const url = checkResult.value.html_url || statusInfo.value?.releases_url || 'https://github.com/ablab/spades/releases'
  if (window.electronAPI?.openExternal) {
    window.electronAPI.openExternal(url)
  } else {
    window.open(url, '_blank', 'noopener,noreferrer')
  }
}

onMounted(() => {
  void loadStatus()
})

onUnmounted(() => {
  stopPolling()
})
</script>

<template>
  <section class="p-card spades-update-card" aria-labelledby="spades-update-heading">
    <div class="card-header-flex">
      <div>
        <div class="card-section-title mb-4">
          <span class="dot-indicator" :class="{ active: statusInfo?.ready, warn: statusInfo && !statusInfo.ready }"></span>
          <h3 id="spades-update-heading">SPAdes 拼接引擎跟踪升级</h3>
        </div>
        <p class="desc-sm">
          跟踪 GitHub 官方 ablab/spades 正式发行版，一键下载托管至本地并在「基因组拼接」页直接选用。
        </p>
      </div>
      <div class="spades-head-actions">
        <button
          type="button"
          class="p-btn p-btn-primary btn-check"
          data-testid="spades-check-update-btn"
          :disabled="isChecking || isUpgrading"
          @click="handleCheckRelease"
        >
          <span v-if="isChecking" class="spinner"></span>
          <span>{{ isChecking ? '正在查询 GitHub...' : '检查 SPAdes 最新版本' }}</span>
        </button>
      </div>
    </div>

    <!-- 当前本地 SPAdes 运行时摘要 -->
    <div class="meta-grid mt-16">
      <div class="meta-item">
        <span class="meta-label">当前版本</span>
        <span class="meta-val" :class="{ highlight: statusInfo?.ready }">
          {{ statusInfo?.version ? `v${statusInfo.version}` : (isLoadingStatus ? '探测中...' : '未安装') }}
        </span>
      </div>
      <div class="meta-item">
        <span class="meta-label">引擎来源</span>
        <span class="meta-val">{{ sourceLabel }}</span>
      </div>
      <div class="meta-item">
        <span class="meta-label">运行方式</span>
        <span class="meta-val">{{ execModeLabel }}</span>
      </div>
      <div class="meta-item">
        <span class="meta-label">省内存模式 (--frugal)</span>
        <span class="meta-val">
          {{ statusInfo?.supports_frugal ? '已支持 (4.3+)' : '需升级至 v4.3.0+' }}
        </span>
      </div>
    </div>

    <div class="repo-strip">
      <button type="button" class="repo-url-box repo-url-btn" @click="openSpadesReleases">
        <span class="repo-url">https://github.com/ablab/spades/releases</span>
        <span class="link-tag">查看发行页</span>
      </button>
      <div v-if="statusInfo?.hint" class="spades-hint-pill" :class="{ 'is-ready': statusInfo?.ready }">
        {{ statusInfo.hint }}
      </div>
    </div>

    <!-- 未安装、运行库不兼容或版本非托管时，提供直达安装/修复按钮 -->
    <div
      v-if="!checkResult.checked && statusInfo && (!statusInfo.ready || statusInfo.source !== 'managed')"
      class="pull-action-deck mt-16"
    >
      <div class="deck-left">
        <span class="desc-sm">
          <template v-if="statusInfo.installed && !statusInfo.ready">
            检测到已安装的 SPAdes 运行探针未通过{{ statusInfo.error ? `（${statusInfo.error}）` : '' }}，点击下方按钮可自动补齐独立 C++ 运行时库并重新验证。
          </template>
          <template v-else>
            推荐托管安装官方 SPAdes v{{ statusInfo.recommended_version || '4.3.0' }} 至项目运行目录，自动携带独立 C++ 运行时库且不影响系统原有环境。
          </template>
        </span>
      </div>
      <div class="deck-right">
        <button
          type="button"
          class="p-btn btn-pull-now"
          data-testid="spades-quick-install-btn"
          :disabled="isUpgrading || statusInfo.exec_mode === 'wsl_missing'"
          @click="handleUpgrade(statusInfo.installed && !statusInfo.ready ? (statusInfo.version || statusInfo.recommended_version || '4.3.0') : (statusInfo.recommended_version || '4.3.0'))"
        >
          <span v-if="isUpgrading" class="spinner white"></span>
          <span>
            <template v-if="isUpgrading">
              {{ statusInfo.installed && !statusInfo.ready ? '正在修复并校验...' : '正在下载与安装...' }}
            </template>
            <template v-else-if="statusInfo.installed && !statusInfo.ready">
              一键修复 SPAdes 运行库 (v{{ statusInfo.version || statusInfo.recommended_version || '4.3.0' }})
            </template>
            <template v-else>
              一键安装 SPAdes v{{ statusInfo.recommended_version || '4.3.0' }}
            </template>
          </span>
        </button>
      </div>
    </div>

    <!-- 检查更新结果区 -->
    <div v-if="checkResult.checked" class="check-feedback mt-16" aria-live="polite">
      <div v-if="checkResult.error" class="banner banner-error" role="alert">
        <div class="banner-body">
          <h4>检查 SPAdes 更新失败</h4>
          <p class="banner-desc text-danger">{{ checkResult.error }}</p>
        </div>
      </div>

      <div v-else-if="checkResult.has_update" class="banner banner-update">
        <div class="banner-body">
          <h4>
            {{ checkResult.needs_install ? '可安装最新官方版本' : '发现 SPAdes 新版本' }}：{{ checkResult.latest_tag || `v${checkResult.latest_version}` }}
          </h4>
          <p class="banner-desc">
            发行包：<code>{{ checkResult.asset_name || 'Linux/Darwin 预编译包' }}</code>
            （{{ formatMb(checkResult.asset_size_bytes) }}）
            <span v-if="checkResult.published_at"> · 发布于 {{ checkResult.published_at.slice(0, 10) }}</span>
          </p>
          <ul v-if="checkResult.release_notes.length > 0" class="spades-notes-list">
            <li v-for="(note, idx) in checkResult.release_notes.slice(0, 6)" :key="idx">{{ note }}</li>
          </ul>
          <div class="mt-12">
            <button
              type="button"
              class="p-btn btn-pull-now"
              data-testid="spades-upgrade-btn"
              :disabled="isUpgrading || !checkResult.asset_available || statusInfo?.exec_mode === 'wsl_missing'"
              @click="handleUpgrade(checkResult.latest_version)"
            >
              <span v-if="isUpgrading" class="spinner white"></span>
              <span>
                {{ isUpgrading ? '正在下载并安装...' : `安装 / 升级至 v${checkResult.latest_version}` }}
              </span>
            </button>
          </div>
        </div>
      </div>

      <div v-else class="banner banner-latest">
        <div class="banner-body">
          <h4>SPAdes 已是最新托管版本 (v{{ checkResult.latest_version }})</h4>
          <p class="banner-desc">与 GitHub ablab/spades 最新正式版一致，可在「基因组拼接」页直接选用。</p>
        </div>
      </div>
    </div>

    <!-- 升级进度条与日志控制台 -->
    <div v-if="upgradeProgress.running || upgradeProgress.logs.length > 0" class="spades-progress-wrap mt-16">
      <div class="spades-prog-head">
        <span class="spades-prog-stage">{{ upgradeProgress.stage || '等待任务状态...' }}</span>
        <span class="spades-prog-pct">{{ Math.round(upgradeProgress.progress) }}%</span>
      </div>
      <progress class="spades-progress-bar" :value="upgradeProgress.progress" max="100"></progress>
      <div v-if="upgradeProgress.error" class="text-danger mt-8" role="alert">
        {{ upgradeProgress.error }}
      </div>
      <div v-if="upgradeProgress.logs.length > 0" class="console-body spades-console-mini mt-8">
        <div v-for="(line, idx) in upgradeProgress.logs" :key="idx" class="console-line">{{ line }}</div>
      </div>
    </div>

    <!-- 低频维护区 -->
    <details v-if="statusInfo?.source === 'managed' && statusInfo?.ready" class="spades-maint-details mt-16">
      <summary>维护工具（重新安装或校验托管目录）</summary>
      <div class="spades-maint-body">
        <p class="desc-sm">
          托管路径：<code>{{ statusInfo.managed_dir }}</code>
          <span v-if="statusInfo.managed_installed_at"> · 安装时间：{{ statusInfo.managed_installed_at }}</span>
        </p>
        <button
          type="button"
          class="p-btn p-btn-outline mt-8"
          :disabled="isUpgrading"
          @click="handleUpgrade(statusInfo.version || statusInfo.recommended_version)"
        >
          重新下载并校验当前版本
        </button>
      </div>
    </details>
  </section>
</template>

<style scoped src="./updatePanel.css"></style>
<style scoped>
.mb-4 {
  margin-bottom: 4px;
}
.mt-8 {
  margin-top: 8px;
}
.mt-12 {
  margin-top: 12px;
}
.dot-indicator.warn {
  background: #f59e0b;
}
.spades-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.repo-url-btn {
  font: inherit;
  text-align: left;
}
.spades-hint-pill {
  font-size: 0.78rem;
  color: #b45309;
  background: #fffbeb;
  border: 1px solid #fde68a;
  padding: 4px 10px;
  border-radius: 6px;
}
.spades-hint-pill.is-ready {
  color: #0f766e;
  background: #f0fdfa;
  border-color: #99f6e4;
}
.spades-notes-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 0.8rem;
  color: #334155;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.spades-progress-wrap {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
}
.spades-prog-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 0.82rem;
  font-weight: 600;
  color: #1e293b;
  margin-bottom: 6px;
}
.spades-prog-pct {
  font-variant-numeric: tabular-nums;
  color: #2563eb;
}
.spades-progress-bar {
  width: 100%;
  height: 8px;
  accent-color: #2563eb;
}
.spades-console-mini {
  max-height: 150px;
  border-radius: 6px;
}
.spades-maint-details {
  border-top: 1px solid #f1f5f9;
  padding-top: 10px;
  font-size: 0.8rem;
  color: #64748b;
}
.spades-maint-details summary {
  cursor: pointer;
  user-select: none;
  font-weight: 600;
}
.spades-maint-body {
  margin-top: 8px;
}
</style>
