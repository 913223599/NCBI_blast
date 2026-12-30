<script setup lang="ts">
/**
 * AppHeader - 全局顶部信息架构栏
 * 提供面包屑定位、Ctrl+K 全局命令面板、硬件微监控胶囊、活跃任务状态、后端连通状态、语言快速切换与设置/帮助直达入口
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAppStore } from '../../stores/app'
import { useAuthStore } from '../../stores/auth'
import { useTaskCenterStore } from '../../stores/taskCenter'
import { apiGet } from '../../bridge/electron-bridge'
import { useI18n } from '../../locales'
import CommandPaletteDialog, { type PaletteAction } from '../common/CommandPaletteDialog.vue'
import CitationsDialog from '../common/CitationsDialog.vue'

interface SystemMetricsPayload {
  cpu_percent?: number | null
  memory_percent?: number | null
  memory_used_gb?: number | null
  memory_total_gb?: number | null
  cpu_cores?: number
  safe_cpu_budget?: number
  sampled_at?: number
  gpu?: {
    available?: boolean
    name?: string
    utilization_percent?: number | null
    used_vram_mb?: number
    total_vram_mb?: number
    free_vram_mb?: number
    vram_percent?: number | null
    temperature_c?: number | null
    source?: string
  }
}

const router = useRouter() as ReturnType<typeof useRouter> | undefined
const route = useRoute() as ReturnType<typeof useRoute> | undefined
const appStore = useAppStore()
const authStore = useAuthStore()
const taskCenter = useTaskCenterStore()
const { t } = useI18n()

const METRICS_POLL_INTERVAL_MS = 5000

const apiOnline = ref<'checking' | 'online' | 'offline'>('checking')
const sysMetrics = ref<SystemMetricsPayload | null>(null)
const showCommandPalette = ref(false)
const showCitationsDialog = ref(false)
let metricsTimer: ReturnType<typeof setInterval> | null = null
let isFetchingMetrics = false

const currentPath = computed(() => route?.path ?? '/')

const stageLabel = computed(() => {
  const meta = route?.meta
  if (typeof meta?.stageKey === 'string' && meta.stageKey) {
    return t(meta.stageKey)
  }
  if (typeof meta?.stage === 'string' && meta.stage) {
    return meta.stage
  }
  return ''
})

const displayPageTitle = computed(() => {
  const meta = route?.meta
  if (typeof meta?.titleKey === 'string' && meta.titleKey) {
    return t(meta.titleKey)
  }
  if (typeof meta?.title === 'string' && meta.title) {
    return meta.title
  }
  return appStore.pageTitle || t('nav.dashboard')
})

function safePush(targetPath: string): void {
  if (router && typeof router.push === 'function') {
    void Promise.resolve(router.push(targetPath)).catch(() => {
      // 路由跳转异常或无路由上下文时忽略
    })
  }
}

const hasMetrics = computed(
  () =>
    sysMetrics.value !== null &&
    (typeof sysMetrics.value.cpu_percent === 'number' || typeof sysMetrics.value.memory_percent === 'number')
)

const metricsLoadLevel = computed<'normal' | 'busy' | 'high'>(() => {
  const m = sysMetrics.value
  if (!m) return 'normal'
  const peak = Math.max(
    typeof m.cpu_percent === 'number' ? m.cpu_percent : 0,
    typeof m.memory_percent === 'number' ? m.memory_percent : 0,
    typeof m.gpu?.utilization_percent === 'number' ? m.gpu.utilization_percent : 0
  )
  if (peak >= 85) return 'high'
  if (peak >= 65) return 'busy'
  return 'normal'
})

const metricsSummary = computed(() => {
  if (!sysMetrics.value) return ''
  const parts: string[] = []
  if (typeof sysMetrics.value.cpu_percent === 'number') {
    parts.push(`CPU ${Math.round(sysMetrics.value.cpu_percent)}%`)
  }
  if (typeof sysMetrics.value.memory_percent === 'number') {
    parts.push(`RAM ${Math.round(sysMetrics.value.memory_percent)}%`)
  }
  const gpu = sysMetrics.value.gpu
  if (gpu?.available) {
    if (typeof gpu.utilization_percent === 'number') {
      parts.push(`GPU ${Math.round(gpu.utilization_percent)}%`)
    } else if (typeof gpu.vram_percent === 'number') {
      parts.push(`VRAM ${Math.round(gpu.vram_percent)}%`)
    } else {
      parts.push('GPU')
    }
  }
  return parts.join(' · ')
})

const metricsTooltip = computed(() => {
  const m = sysMetrics.value
  if (!m) return t('header.metrics_tooltip_default')
  const lines: string[] = []
  if (typeof m.cpu_percent === 'number') {
    lines.push(
      t('header.metrics_cpu', {
        percent: Math.round(m.cpu_percent),
        cores: m.cpu_cores ?? '-',
        budget: m.safe_cpu_budget ?? '-',
      })
    )
  } else {
    lines.push(
      t('header.metrics_cores', { cores: m.cpu_cores ?? '-', budget: m.safe_cpu_budget ?? '-' })
    )
  }
  if (typeof m.memory_used_gb === 'number' && typeof m.memory_total_gb === 'number') {
    lines.push(
      t('header.metrics_mem', {
        used: m.memory_used_gb,
        total: m.memory_total_gb,
        percent: m.memory_percent ?? 0,
      })
    )
  }
  if (m.gpu?.available) {
    if (typeof m.gpu.utilization_percent === 'number') {
      lines.push(
        t('header.metrics_gpu_detail', {
          name: m.gpu.name || 'CUDA',
          util: Math.round(m.gpu.utilization_percent),
          used: m.gpu.used_vram_mb ?? 0,
          total: m.gpu.total_vram_mb ?? 0,
          temp: m.gpu.temperature_c ?? '-',
        })
      )
    } else {
      lines.push(
        t('header.metrics_gpu', {
          name: m.gpu.name || 'CUDA',
          free: m.gpu.free_vram_mb ?? 0,
          total: m.gpu.total_vram_mb ?? 0,
        })
      )
    }
  }
  return lines.join('\n')
})

async function probeBackendHealth(): Promise<void> {
  apiOnline.value = 'checking'
  try {
    const res = await apiGet('/api/health')
    apiOnline.value = res && res.status === 'ok' ? 'online' : 'offline'
  } catch {
    apiOnline.value = 'offline'
  }
}

async function fetchSystemMetrics(force = false): Promise<void> {
  if (isFetchingMetrics) return
  isFetchingMetrics = true
  try {
    const endpoint = force ? '/api/core/system_metrics?force=true' : '/api/core/system_metrics'
    const res = await apiGet(endpoint)
    if (res && (typeof res.cpu_percent === 'number' || typeof res.memory_percent === 'number')) {
      sysMetrics.value = res
    }
  } catch {
    // 离线或单测环境静默跳过，不打断界面
  } finally {
    isFetchingMetrics = false
  }
}

function handleVisibilityChange(): void {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    void fetchSystemMetrics(true)
  }
}

function toggleLocale(): void {
  const next = appStore.locale === 'zh_CN' ? 'en_US' : 'zh_CN'
  appStore.setLocale(next)
  appStore.showNotification(
    next === 'zh_CN' ? t('header.locale_switched_zh') : t('header.locale_switched_en'),
    'info'
  )
}

function handlePaletteNavigate(path: string, title: string): void {
  safePush(path)
  appStore.setPageTitle(title)
}

function handlePaletteAction(action: PaletteAction): void {
  if (action === 'citations') {
    showCitationsDialog.value = true
  } else if (action === 'toggle-locale') {
    toggleLocale()
  } else if (action === 'probe-health') {
    void probeBackendHealth()
    void fetchSystemMetrics(true)
  } else if (action === 'open-task-center') {
    taskCenter.openDrawer()
  }
}

function handleGlobalKeydown(event: KeyboardEvent): void {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    showCommandPalette.value = !showCommandPalette.value
  }
}

onMounted(() => {
  void probeBackendHealth()
  void fetchSystemMetrics(true)
  window.addEventListener('keydown', handleGlobalKeydown)
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibilityChange)
  }
  metricsTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
    void fetchSystemMetrics(false)
  }, METRICS_POLL_INTERVAL_MS)
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleGlobalKeydown)
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
  if (metricsTimer !== null) {
    clearInterval(metricsTimer)
    metricsTimer = null
  }
})
</script>

<template>
  <header class="app-header">
    <div class="header-left">
      <button
        v-if="currentPath !== '/'"
        type="button"
        class="crumb-home"
        :aria-label="t('header.aria_home')"
        @click="safePush('/')"
      >
        {{ t('header.home') }}
      </button>
      <span v-if="currentPath !== '/'" class="crumb-sep" aria-hidden="true">/</span>
      <template v-if="currentPath !== '/' && stageLabel && stageLabel !== displayPageTitle">
        <span class="crumb-stage">{{ stageLabel }}</span>
        <span class="crumb-sep" aria-hidden="true">/</span>
      </template>
      <span class="page-title">{{ displayPageTitle }}</span>
    </div>

    <div class="header-actions" :aria-label="t('header.aria_actions')">
      <button
        type="button"
        class="header-search-btn"
        :title="t('header.quick_jump_title')"
        :aria-label="t('header.aria_palette')"
        @click="showCommandPalette = true"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <span>{{ t('header.quick_jump') }}</span>
        <kbd class="kbd-chip">Ctrl+K</kbd>
      </button>

      <button
        v-if="hasMetrics"
        type="button"
        class="header-pill metrics-pill"
        :class="`metrics-${metricsLoadLevel}`"
        :title="metricsTooltip"
        :aria-label="t('header.metrics_aria')"
        @click="() => fetchSystemMetrics(true)"
      >
        <span>{{ metricsSummary }}</span>
      </button>

      <button
        type="button"
        class="header-pill task-center-btn"
        :class="{ 'pill-running': taskCenter.activeCount > 0 }"
        :title="t('header.task_center_title')"
        :aria-label="t('header.task_center_aria')"
        :aria-expanded="taskCenter.drawerOpen"
        @click="taskCenter.toggleDrawer()"
      >
        <span v-if="taskCenter.activeCount > 0" class="dot-pulse" aria-hidden="true"></span>
        <svg
          v-else
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          aria-hidden="true"
        >
          <path d="M9 11l3 3L22 4" />
          <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
        </svg>
        <span>{{ t('header.task_center_label') }}</span>
        <span v-if="taskCenter.activeCount > 0" class="task-count-badge">
          {{ taskCenter.activeCount }}
        </span>
      </button>

      <button
        type="button"
        class="header-pill"
        :class="`status-${apiOnline}`"
        :title="t('header.health_title')"
        @click="probeBackendHealth"
      >
        <span class="status-dot" aria-hidden="true"></span>
        <span>{{ apiOnline === 'online' ? t('header.status_online') : apiOnline === 'offline' ? t('header.status_offline') : t('header.status_checking') }}</span>
      </button>

      <div
        v-if="authStore.authenticated && authStore.currentUser"
        class="header-auth-chip"
        data-testid="header-auth-user"
      >
        <span class="header-auth-name">
          {{ authStore.currentUser.display_name || authStore.currentUser.username }}
        </span>
        <span class="header-auth-role">{{ authStore.currentUser.role }}</span>
        <button
          type="button"
          class="header-auth-logout"
          data-testid="header-auth-logout-btn"
          :title="t('cloud_db.auth.logout_btn')"
          @click="authStore.logout()"
        >
          {{ t('cloud_db.auth.logout_btn') }}
        </button>
      </div>

      <button
        type="button"
        class="header-icon-btn"
        :title="t('header.locale_title')"
        :aria-label="t('header.locale_aria')"
        @click="toggleLocale"
      >
        {{ appStore.locale === 'zh_CN' ? '中' : 'EN' }}
      </button>

      <button
        type="button"
        class="header-icon-btn"
        :title="t('header.help_title')"
        :aria-label="t('header.help_aria')"
        @click="safePush('/help')"
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="12" cy="12" r="10" />
          <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
          <line x1="12" y1="17" x2="12.01" y2="17" />
        </svg>
      </button>

      <button
        type="button"
        class="header-icon-btn"
        :title="t('header.settings_title')"
        :aria-label="t('header.settings_aria')"
        @click="safePush('/settings')"
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.6a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
      </button>
    </div>

    <CommandPaletteDialog
      v-model:open="showCommandPalette"
      @navigate="handlePaletteNavigate"
      @action="handlePaletteAction"
    />
    <CitationsDialog v-model:open="showCitationsDialog" />
  </header>
</template>

<style scoped>
.app-header {
  height: 52px;
  min-height: 52px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 20px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-color);
  gap: 12px;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.crumb-home {
  background: transparent;
  color: var(--text-secondary);
  font-size: 0.875rem;
  font-weight: 500;
  padding: 2px 6px;
  border-radius: 4px;
}

.crumb-home:hover {
  background: var(--bg-subtle);
  color: var(--accent-blue);
}

.crumb-sep {
  color: var(--text-muted);
  font-size: 0.85rem;
}

.crumb-stage {
  font-size: 0.85rem;
  font-weight: 500;
  color: var(--text-secondary);
  white-space: nowrap;
}

.page-title {
  font-size: 1rem;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.header-auth-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--bg-subtle);
  border: 1px solid var(--border-color);
  font-size: 12px;
}

.header-auth-name {
  font-weight: 600;
  color: var(--text-primary);
}

.header-auth-role {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--status-running-bg);
  color: var(--accent-blue-hover);
  font-size: 11px;
  font-weight: 600;
}

.header-auth-logout {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  padding: 0 2px;
}

.header-auth-logout:hover {
  color: var(--tone-error-fg);
}

.header-search-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  font-size: 0.78rem;
  color: var(--text-secondary);
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  transition: background-color 0.15s, border-color 0.15s, color 0.15s;
}

.header-search-btn:hover {
  background: var(--bg-subtle);
  border-color: var(--border-strong);
  color: var(--text-primary);
}

.kbd-chip {
  font-size: 0.68rem;
  font-weight: 600;
  color: var(--text-muted);
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 4px;
  padding: 1px 5px;
}

.header-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border: 1px solid var(--border-color);
  transition: background-color 0.15s, border-color 0.15s;
}

.header-pill:hover {
  background: var(--border-color);
}

.metrics-pill {
  font-variant-numeric: tabular-nums;
  background: var(--bg-surface);
  color: var(--bio-slate-700);
}

.metrics-pill.metrics-busy {
  background: var(--tone-warning-bg);
  color: var(--bio-amber-700);
  border-color: var(--tone-warning-border);
}

.metrics-pill.metrics-high {
  background: var(--tone-error-bg);
  color: var(--tone-error-fg);
  border-color: var(--tone-error-border);
}

.pill-running {
  background: var(--accent-blue-soft);
  color: var(--accent-blue-hover);
  border-color: var(--accent-blue-border);
}

.task-count-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-blue);
  color: var(--bio-white);
  font-size: 0.7rem;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.status-dot,
.dot-pulse {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.dot-pulse {
  background: var(--accent-blue);
}

.status-online .status-dot {
  background: var(--accent-green);
}

.status-offline .status-dot {
  background: var(--accent-red);
}

.status-checking .status-dot {
  background: var(--tone-warning-accent);
}

.header-icon-btn {
  min-width: 32px;
  height: 32px;
  padding: 0 8px;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  border: 1px solid transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.78rem;
  font-weight: 700;
  transition: background-color 0.15s, color 0.15s, border-color 0.15s;
}

.header-icon-btn:hover {
  background: var(--bg-subtle);
  color: var(--text-primary);
  border-color: var(--border-color);
}
</style>
