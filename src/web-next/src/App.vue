<script setup lang="ts">
/**
 * App.vue - 应用根组件
 * 负责整体布局：侧边栏 + 头部 + 路由视图
 */
import { onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import AppSidebar from './components/layout/AppSidebar.vue'
import AppHeader from './components/layout/AppHeader.vue'
import NotificationStack from './components/common/NotificationStack.vue'
import AppConfirmDialog from './components/common/AppConfirmDialog.vue'
import TaskCenterDrawer from './components/common/TaskCenterDrawer.vue'
import AuthGateOverlay from './components/auth/AuthGateOverlay.vue'
import { useAppStore } from './stores/app'
import type { NotificationItem } from './stores/app'
import { useAuthStore } from './stores/auth'
import { setupBridge, getBridge, getClientId, onEvent } from './bridge'
import { useBlastStore } from './stores/blast'
import { useStrainStore } from './stores/strain'
import { useWorkflowBusStore } from './stores/workflowBus'
import { useTaskCenterStore } from './stores/taskCenter'
import { registerAppCloseConfirmHandler } from './composables/useAppCloseConfirm'
import { createLogger } from './utils/logger'

const logger = createLogger('App')
const appStore = useAppStore()
const authStore = useAuthStore()
const router = useRouter() as ReturnType<typeof useRouter> | undefined
const workflowBus = useWorkflowBusStore()
const taskCenterStore = useTaskCenterStore()

if (router && typeof router.push === 'function') {
  workflowBus.registerRouter(router)
}

interface BioStationWindow extends Window {
  app?: {
    handleFileLoaded: (content: string, type: string, path: string) => Promise<void>
    handleFilesDropped: (paths: string[]) => Promise<void>
    showNotification: (msg: string, type?: NotificationItem['type']) => void
  }
  _onDetailedResultsReady?: (hits: unknown) => void
}

onMounted(async () => {
  appStore.initSidebarState()
  const blastStore = useBlastStore()
  const strainStore = useStrainStore()
  const win = window as BioStationWindow

  const globalApp = {
    handleFileLoaded: async (_content: string, type: string, path: string) => {
      if (type === 'fasta' || type === 'sequence' || !type) {
        if (path.toLowerCase().endsWith('.zip')) {
          appStore.showNotification(`正在解压并识别序列: ${path.split(/[/\\]/).pop()}`, 'info')
          const res = await getBridge().process_blast_files([path])
          if (res && res.success && res.paths) {
            res.paths.forEach((p: string) => blastStore.addFile(p))
            appStore.showNotification(`成功载入 ${res.paths.length} 条序列`, 'success')
          }
        } else {
          blastStore.addFile(path)
          appStore.showNotification(`已添加序列文件: ${path.split(/[/\\]/).pop()}`, 'success')
        }
      } else {
        appStore.showNotification('检测到非序列文件，请在对应工作台面板中载入', 'info')
      }
    },
    handleFilesDropped: async (paths: string[]) => {
      appStore.showNotification(`正在处理 ${paths.length} 个比对项...`, 'info')
      const res = await getBridge().process_blast_files(paths)
      if (res && res.success && res.paths) {
        res.paths.forEach((p: string) => blastStore.addFile(p))
        appStore.showNotification(`成功导入 ${res.paths.length} 个比对文件`, 'success')
      } else {
        paths.forEach((p) => blastStore.addFile(p))
      }
    },
    showNotification: (msg: string, type: NotificationItem['type'] = 'info') => {
      appStore.showNotification(msg, type)
    },
  }

  if (typeof window !== 'undefined') {
    win.app = globalApp
  }

  try {
    const bridge = await setupBridge()

    const clientId = getClientId()
    if (!clientId || clientId === 'unknown') {
      appStore.showNotification('检测到系统版本更新，请刷新页面以加载最新组件', 'warning')
      window.location.reload()
      return
    }

    cleanupAppBridgeEvent?.()
    cleanupAppBridgeEvent = onEvent((type: string, data: unknown) => {
      if (type === 'single_result_update') {
        try {
          const resultObj = typeof data === 'string' ? JSON.parse(data) : data
          blastStore.appendSingleResult(resultObj)
        } catch (e) {
          logger.error('Failed to parse single result stream', e)
        }
      } else if (type === 'translation_done') {
        try {
          const dataObj = (typeof data === 'string' ? JSON.parse(data) : data) as {
            original?: string
            translated?: string
          }
          if (dataObj.original && dataObj.translated) {
            blastStore.updateTranslation(dataObj.original, dataObj.translated)
          }
        } catch (e) {
          logger.error('Failed to parse translation update', e)
        }
      } else if (type === 'detailed_results_ready') {
        try {
          const hits = typeof data === 'string' ? JSON.parse(data) : data
          win._onDetailedResultsReady?.(hits)
        } catch (e) {
          logger.error('Failed to parse detailed results stream', e)
        }
      }
    })

    if (typeof bridge.on_page_ready === 'function') {
      bridge.on_page_ready()
    }

    await appStore.fetchTranslations()

    const blastWithLoader = blastStore as typeof blastStore & { loadAllHistory?: () => Promise<void> }
    void Promise.allSettled([
      authStore.initAuthGate(),
      strainStore.initFromDatabase(),
      taskCenterStore.init(),
      typeof blastWithLoader.loadAllHistory === 'function'
        ? blastWithLoader.loadAllHistory()
        : Promise.resolve(),
    ])
  } catch (err) {
    logger.error('初始化链崩溃:', err)
  }
})

function preventDefaultDrag(e: DragEvent) {
  e.preventDefault()
}

let cleanupCloseConfirm: (() => void) | null = null
let cleanupAppBridgeEvent: (() => void) | null = null

onMounted(() => {
  window.addEventListener('dragover', preventDefaultDrag, false)
  window.addEventListener('drop', preventDefaultDrag, false)
  cleanupCloseConfirm = registerAppCloseConfirmHandler({
    getActiveTaskCount: () => taskCenterStore.activeCount,
  })
})

onUnmounted(() => {
  window.removeEventListener('dragover', preventDefaultDrag, false)
  window.removeEventListener('drop', preventDefaultDrag, false)
  cleanupAppBridgeEvent?.()
  cleanupAppBridgeEvent = null
  cleanupCloseConfirm?.()
  cleanupCloseConfirm = null
  taskCenterStore.dispose()
})
</script>

<template>
  <div id="bio-station" :class="{ 'sidebar-collapsed': appStore.sidebarCollapsed }">
    <AppSidebar />
    <div class="main-wrapper">
      <AppHeader />
      <main class="main-content">
        <RouterView v-slot="{ Component }">
          <KeepAlive :max="6" :exclude="['HelpView']">
            <component :is="Component" />
          </KeepAlive>
        </RouterView>
      </main>
    </div>
    <TaskCenterDrawer />
    <NotificationStack />
    <AppConfirmDialog />
    <AuthGateOverlay />
  </div>
</template>

<style>
#bio-station {
  display: flex;
  width: 100vw;
  height: 100vh;
  overflow: hidden;
  background: var(--bg-page);
  font-family: 'Inter', 'Segoe UI', -apple-system, sans-serif;
}

.main-wrapper {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.main-content {
  flex: 1;
  overflow: auto;
  padding: 0;
  position: relative;
}
</style>
