<script setup lang="ts">
/**
 * BioDrawer - 全站统一侧边滑出抽屉组件
 * 支持左右滑出、Esc 与遮罩点击关闭、头部/内容/底部插槽、可选 Teleport 到 body 及滚动链阻断。
 */
import { onMounted, onUnmounted } from 'vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title?: string
    subtitle?: string
    side?: 'right' | 'left'
    size?: 'sm' | 'md' | 'lg' | 'xl'
    closeOnBackdrop?: boolean
    showCloseButton?: boolean
    bodyPadding?: boolean
    teleport?: boolean
    drawerTestId?: string
    closeTestId?: string
    panelClass?: string
  }>(),
  {
    title: '',
    subtitle: '',
    side: 'right',
    size: 'md',
    closeOnBackdrop: true,
    showCloseButton: true,
    bodyPadding: true,
    teleport: false,
    drawerTestId: undefined,
    closeTestId: undefined,
    panelClass: '',
  }
)

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'close'): void
}>()

function requestClose(): void {
  emit('update:open', false)
  emit('close')
}

function handleBackdropClick(): void {
  if (props.closeOnBackdrop) {
    requestClose()
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && props.open && props.closeOnBackdrop) {
    requestClose()
  }
}

onMounted(() => {
  document.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <Teleport to="body" :disabled="!teleport">
    <Transition name="bio-drawer-fade">
      <div
        v-if="open"
        class="bio-drawer-backdrop"
        :class="`align-${side}`"
        @click.self="handleBackdropClick"
      >
        <aside
          :data-testid="drawerTestId"
          class="bio-drawer-panel"
          :class="[`side-${side}`, `size-${size}`, panelClass]"
          :aria-label="title || '侧边抽屉面板'"
        >
          <header v-if="title || $slots.header || showCloseButton" class="bio-drawer-header">
            <div class="bio-drawer-heading">
              <slot name="header">
                <h2 v-if="title" class="bio-drawer-title">{{ title }}</h2>
                <p v-if="subtitle" class="bio-drawer-subtitle">{{ subtitle }}</p>
              </slot>
            </div>
            <div class="bio-drawer-head-right">
              <slot name="header-actions" />
              <button
                v-if="showCloseButton"
                type="button"
                :data-testid="closeTestId"
                class="bio-drawer-close"
                aria-label="关闭抽屉"
                @click="requestClose"
              >
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            </div>
          </header>

          <div class="bio-drawer-body" :class="{ 'no-padding': !bodyPadding }">
            <slot />
          </div>

          <footer v-if="$slots.footer" class="bio-drawer-footer">
            <slot name="footer" />
          </footer>
        </aside>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.bio-drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  background: var(--backdrop-bg);
  backdrop-filter: var(--backdrop-blur);
  display: flex;
  overscroll-behavior: contain;
}
.bio-drawer-backdrop.align-right {
  justify-content: flex-end;
}
.bio-drawer-backdrop.align-left {
  justify-content: flex-start;
}
.bio-drawer-panel {
  height: 100%;
  max-width: calc(100% - 24px);
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  border-inline-start: 1px solid var(--border-color);
  box-shadow: var(--shadow-lg);
  min-width: 0;
  box-sizing: border-box;
}
.bio-drawer-panel.side-left {
  border-inline-start: none;
  border-inline-end: 1px solid var(--border-color);
}
.bio-drawer-panel.size-sm { width: 340px; }
.bio-drawer-panel.size-md { width: 440px; }
.bio-drawer-panel.size-lg { width: 580px; }
.bio-drawer-panel.size-xl { width: 760px; }

.bio-drawer-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 15px 18px;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-surface);
  flex-shrink: 0;
}
.bio-drawer-heading {
  min-width: 0;
  flex: 1;
}
.bio-drawer-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--text-strong);
  letter-spacing: -0.01em;
}
.bio-drawer-subtitle {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.bio-drawer-head-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.bio-drawer-close {
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  width: 28px;
  height: 28px;
  border-radius: var(--radius-sm);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: background-color var(--bio-transition-fast), border-color var(--bio-transition-fast), color var(--bio-transition-fast);
}
.bio-drawer-close:hover {
  background: var(--bg-subtle);
  border-color: var(--border-color);
  color: var(--text-strong);
}
.bio-drawer-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 16px 18px;
  box-sizing: border-box;
}
.bio-drawer-body.no-padding {
  padding: 0;
}
.bio-drawer-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 18px;
  border-top: 1px solid var(--border-color);
  background: var(--bg-surface);
  flex-shrink: 0;
}
.bio-drawer-fade-enter-active,
.bio-drawer-fade-leave-active {
  transition: opacity var(--bio-transition-base);
}
.bio-drawer-fade-enter-from,
.bio-drawer-fade-leave-to {
  opacity: 0;
}
@media (prefers-reduced-motion: no-preference) {
  .bio-drawer-fade-enter-active .bio-drawer-panel,
  .bio-drawer-fade-leave-active .bio-drawer-panel {
    transition: transform var(--bio-transition-base);
  }
  .bio-drawer-fade-enter-from .bio-drawer-panel.side-right,
  .bio-drawer-fade-leave-to .bio-drawer-panel.side-right {
    transform: translateX(28px);
  }
  .bio-drawer-fade-enter-from .bio-drawer-panel.side-left,
  .bio-drawer-fade-leave-to .bio-drawer-panel.side-left {
    transform: translateX(-28px);
  }
}
</style>
