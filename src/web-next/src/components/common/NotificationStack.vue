<script setup lang="ts">
/**
 * NotificationStack - 全局通知提示组件
 */
import { nextTick, onMounted, ref, watch } from 'vue'
import { useAppStore, type NotificationItem } from '../../stores/app'
import { createLogger } from '../../utils/logger'

const logger = createLogger('NotificationStack')
const appStore = useAppStore()
const stackRef = ref<HTMLElement | null>(null)
const copiedId = ref<number | null>(null)

function syncPopoverState(count: number): void {
  const el = stackRef.value as (HTMLElement & { showPopover?: () => void; hidePopover?: () => void }) | null
  if (!el) return
  try {
    if (count > 0) {
      el.showPopover?.()
    } else {
      el.hidePopover?.()
    }
  } catch (err) {
    logger.debug('Popover API unavailable or skipped in current environment:', err)
  }
}

watch(
  () => appStore.notifications.length,
  async (count) => {
    await nextTick()
    syncPopoverState(count)
  }
)

onMounted(() => {
  syncPopoverState(appStore.notifications.length)
})

async function copyNotificationError(notif: NotificationItem): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(notif.message)
      copiedId.value = notif.id
      setTimeout(() => {
        if (copiedId.value === notif.id) {
          copiedId.value = null
        }
      }, 1500)
    }
  } catch (err) {
    logger.debug('Copy error notification failed:', err)
  }
}
</script>

<template>
  <div
    ref="stackRef"
    popover="manual"
    class="notification-stack"
    role="region"
    aria-label="系统通知"
    aria-live="polite"
  >
    <TransitionGroup name="notif">
      <div
        v-for="notif in appStore.notifications"
        :key="notif.id"
        class="notification"
        :class="notif.type"
        role="status"
      >
        <span class="notif-message">{{ notif.message }}</span>
        <div class="notif-actions">
          <button
            v-if="notif.type === 'error'"
            type="button"
            class="notif-copy-btn"
            data-testid="copy-notification-btn"
            title="复制错误信息"
            @click="copyNotificationError(notif)"
          >
            {{ copiedId === notif.id ? '已复制' : '复制' }}
          </button>
          <button
            type="button"
            class="notif-close-btn"
            data-testid="dismiss-notification-btn"
            aria-label="关闭通知"
            title="关闭"
            @click="appStore.dismissNotification(notif.id)"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
      </div>
    </TransitionGroup>
  </div>
</template>

<style scoped>
.notification-stack {
  position: fixed;
  top: auto;
  left: auto;
  bottom: 20px;
  right: 20px;
  margin: 0;
  padding: 0;
  border: none;
  background: transparent;
  overflow: visible;
  z-index: var(--z-toast);
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}

.notification {
  pointer-events: auto;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 14px;
  border-radius: 8px;
  color: var(--bio-white);
  font-size: 0.875rem;
  font-weight: 500;
  max-width: 380px;
  box-shadow: 0 10px 24px rgba(15, 23, 42, 0.22);
}

.notif-message {
  flex: 1;
  line-height: 1.45;
  word-break: break-word;
}

.notif-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.notif-copy-btn {
  border: 1px solid rgba(255, 255, 255, 0.45);
  background: rgba(255, 255, 255, 0.16);
  color: var(--bio-white);
  border-radius: 5px;
  font-size: 0.72rem;
  font-weight: 600;
  padding: 2px 7px;
  cursor: pointer;
}

.notif-copy-btn:hover {
  background: rgba(255, 255, 255, 0.28);
}

.notif-close-btn {
  border: none;
  background: transparent;
  color: rgba(255, 255, 255, 0.85);
  padding: 2px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;
  cursor: pointer;
}

.notif-close-btn:hover {
  background: rgba(255, 255, 255, 0.2);
  color: var(--bio-white);
}

.notification.info { background: rgba(59, 130, 246, 0.94); }
.notification.success { background: rgba(16, 185, 129, 0.94); }
.notification.warning { background: rgba(245, 158, 11, 0.94); }
.notification.error { background: rgba(220, 38, 38, 0.96); }

.notif-enter-active { animation: slideIn 0.3s ease-out; }
.notif-leave-active { animation: slideOut 0.3s ease-in; }

@keyframes slideIn {
  from { transform: translateX(100px); opacity: 0; }
  to { transform: translateX(0); opacity: 1; }
}

@keyframes slideOut {
  from { transform: translateX(0); opacity: 1; }
  to { transform: translateX(100px); opacity: 0; }
}
</style>
