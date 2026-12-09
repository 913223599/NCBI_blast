<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { onEvent } from '../../bridge'
import { useI18n } from '../../locales'
import CloudDbAuthTab from './cloud_db/CloudDbAuthTab.vue'
import CloudDbConflictsTab from './cloud_db/CloudDbConflictsTab.vue'
import CloudDbConnectionsTab from './cloud_db/CloudDbConnectionsTab.vue'
import CloudDbSyncTab from './cloud_db/CloudDbSyncTab.vue'
import { useCloudDbAuth } from './cloud_db/useCloudDbAuth'
import { useCloudDbConnections } from './cloud_db/useCloudDbConnections'
import { useCloudDbSync } from './cloud_db/useCloudDbSync'

export type CloudDbTabId = 'connections' | 'sync' | 'conflicts' | 'auth'

const { t } = useI18n()

const connections = useCloudDbConnections()
const sync = useCloudDbSync(connections.profiles)
const auth = useCloudDbAuth()

const activeTab = ref<CloudDbTabId>('connections')
const tabButtonRefs = ref<Array<HTMLButtonElement | null>>([])

const tabs: Array<{ id: CloudDbTabId; labelKey: string }> = [
  { id: 'connections', labelKey: 'cloud_db.tab_connections' },
  { id: 'sync', labelKey: 'cloud_db.tab_sync' },
  { id: 'conflicts', labelKey: 'cloud_db.tab_conflicts' },
  { id: 'auth', labelKey: 'cloud_db.tab_auth' },
]

function setTabButtonRef(el: unknown, index: number): void {
  tabButtonRefs.value[index] = el instanceof HTMLButtonElement ? el : null
}

function selectTab(tabId: CloudDbTabId, focusTab = false): void {
  activeTab.value = tabId
  const idx = tabs.findIndex((item) => item.id === tabId)
  if (idx < 0) return
  const btn = tabButtonRefs.value[idx]
  if (!btn) return
  if (focusTab) {
    btn.focus()
  }
  btn.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}

function handleTabKeydown(event: KeyboardEvent, currentIndex: number): void {
  let nextIndex = -1
  if (event.key === 'ArrowRight') {
    nextIndex = (currentIndex + 1) % tabs.length
  } else if (event.key === 'ArrowLeft') {
    nextIndex = (currentIndex - 1 + tabs.length) % tabs.length
  } else if (event.key === 'Home') {
    nextIndex = 0
  } else if (event.key === 'End') {
    nextIndex = tabs.length - 1
  }
  if (nextIndex < 0) return
  event.preventDefault()
  const target = tabs[nextIndex]
  if (target) {
    selectTab(target.id, true)
  }
}

let unsubscribeEvents: (() => void) | null = null

onMounted(() => {
  void connections.loadConfigs()
  void sync.refreshAllSyncState(true)
  void auth.loadAuthStatus()
  void auth.loadAuthUsers()
  void auth.loadAuthInvites()
  void auth.loadAuthAuditLogs()
  unsubscribeEvents = onEvent((eventType, data) => {
    connections.handleConnectionEvent(eventType, data)
    sync.handleSyncEvent(eventType, data)
  })
})

onUnmounted(() => {
  sync.cleanupTimers()
  if (unsubscribeEvents) {
    unsubscribeEvents()
    unsubscribeEvents = null
  }
})
</script>

<template>
  <div class="panel">
    <header class="panel-header">
      <div class="cloud-header-row">
        <div>
          <h2>{{ t('cloud_db.title') }}</h2>
          <p class="desc">{{ t('cloud_db.subtitle') }}</p>
        </div>
      </div>
      <div class="cloud-scope-banner">
        {{ t('cloud_db.scope_notice') }}
      </div>
    </header>

    <div class="cloud-meta-strip">
      <div class="cloud-driver-pill">
        <span class="p-status-dot" :class="{ active: connections.driverAvailable.value }"></span>
        <span>
          {{
            connections.driverAvailable.value
              ? t('cloud_db.driver_ready', { driver: connections.driverName.value })
              : t('cloud_db.driver_missing', { driver: connections.driverName.value })
          }}
        </span>
      </div>
      <span class="cloud-secret-hint">
        {{ t('cloud_db.secret_isolation_hint', { path: connections.secretStoreRel.value }) }}
      </span>
    </div>

    <div v-if="connections.loading.value && connections.profiles.value.length === 0" class="cloud-loading-box">
      <div class="spinner"></div>
      <span>{{ t('cloud_db.loading') }}</span>
    </div>

    <div v-if="connections.loadError.value" class="cloud-error-box">
      <span>{{ connections.loadError.value }}</span>
    </div>

    <div
      class="cloud-tablist"
      role="tablist"
      :aria-label="t('cloud_db.tabs_aria_label')"
    >
      <button
        v-for="(tab, idx) in tabs"
        :id="`cloud-db-tab-${tab.id}`"
        :key="tab.id"
        :ref="(el) => setTabButtonRef(el, idx)"
        type="button"
        role="tab"
        class="cloud-tab-btn"
        :data-testid="`cloud-db-tab-${tab.id}`"
        :aria-selected="activeTab === tab.id ? 'true' : 'false'"
        :aria-controls="`cloud-db-panel-${tab.id}`"
        :tabindex="activeTab === tab.id ? 0 : -1"
        @click="selectTab(tab.id)"
        @keydown="handleTabKeydown($event, idx)"
      >
        <span class="cloud-tab-label">{{ t(tab.labelKey) }}</span>
        <span
          v-if="tab.id === 'conflicts' && sync.openConflictCount.value > 0"
          class="cloud-tab-badge cloud-tab-badge-fail"
          data-testid="cloud-db-tab-conflicts-badge"
        >
          {{ sync.openConflictCount.value }}
        </span>
        <span
          v-if="tab.id === 'auth' && !auth.authEnabled.value"
          class="cloud-tab-badge cloud-tab-badge-warn"
          data-testid="cloud-db-tab-auth-standby"
        >
          {{ t('cloud_db.auth.standby_badge') }}
        </span>
      </button>
    </div>

    <div
      id="cloud-db-panel-connections"
      role="tabpanel"
      aria-labelledby="cloud-db-tab-connections"
      :hidden="activeTab !== 'connections'"
    >
      <CloudDbConnectionsTab :ctx="connections" />
    </div>

    <div
      id="cloud-db-panel-sync"
      role="tabpanel"
      aria-labelledby="cloud-db-tab-sync"
      :hidden="activeTab !== 'sync'"
    >
      <CloudDbSyncTab :ctx="sync" />
    </div>

    <div
      id="cloud-db-panel-conflicts"
      role="tabpanel"
      aria-labelledby="cloud-db-tab-conflicts"
      :hidden="activeTab !== 'conflicts'"
    >
      <CloudDbConflictsTab :ctx="sync" />
    </div>

    <div
      id="cloud-db-panel-auth"
      role="tabpanel"
      aria-labelledby="cloud-db-tab-auth"
      :hidden="activeTab !== 'auth'"
    >
      <CloudDbAuthTab
        :ctx="auth"
        :auth-profile-configured="connections.authProfileConfigured.value"
        :auth-schema-ready="connections.authSchemaReady.value"
        @go-to-connections="selectTab('connections', true)"
      />
    </div>
  </div>
</template>

<style scoped src="./cloudDbPanel.css"></style>
