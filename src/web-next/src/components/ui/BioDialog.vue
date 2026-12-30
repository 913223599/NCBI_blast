<script setup lang="ts">
/**
 * BioDialog - 基于原生 <dialog> 的全站统一模态弹窗底座
 * 严格遵循 Modern Web Guidance `dialog` 规范与项目 A11y 守卫：
 * - 使用 safeShowModal()/safeCloseDialog()，提供顶层渲染、焦点管理与 Esc 关闭，不附加冗余 role/aria-modal
 * - 通过 closedby="any" + pointerdown/pointerup 坐标边界检测提供跨浏览器遮罩点击关闭
 * - 使用 overscroll-behavior: contain 阻断模态背景滚动链
 */
import { computed, h, nextTick, onActivated, onMounted, onUnmounted, ref, Teleport, useId, watch, type Component, type SetupContext } from 'vue'
import { safeCloseDialog, safeShowModal } from '../../utils/dialogHelper'

const props = withDefaults(
  defineProps<{
    open: boolean
    title?: string
    subtitle?: string
    size?: 'sm' | 'md' | 'lg' | 'xl' | 'full'
    closeOnBackdrop?: boolean
    showCloseButton?: boolean
    bodyPadding?: boolean
    teleport?: boolean
    mountWhenClosed?: boolean
    titleId?: string
    dialogTestId?: string
    closeTestId?: string
    dialogClass?: string
    surfaceClass?: string
  }>(),
  {
    title: '',
    subtitle: '',
    size: 'md',
    closeOnBackdrop: true,
    showCloseButton: true,
    bodyPadding: true,
    teleport: false,
    mountWhenClosed: false,
    titleId: '',
    dialogTestId: undefined,
    closeTestId: undefined,
    dialogClass: '',
    surfaceClass: '',
  }
)

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'close'): void
}>()

const dialogRef = ref<HTMLDialogElement | null>(null)
const fallbackHeadingId = `bio-dlg-title-${useId()}`
const headingId = computed(() => props.titleId || fallbackHeadingId)
let pressedOutside = false
let boundDialog: HTMLDialogElement | null = null

const hasNativeShowModal = (): boolean =>
  typeof HTMLDialogElement !== 'undefined' &&
  typeof HTMLDialogElement.prototype.showModal === 'function'

function isPointerOutside(event: PointerEvent, dialog: HTMLDialogElement): boolean {
  const rect = dialog.getBoundingClientRect()
  return (
    event.clientX < rect.left ||
    event.clientX > rect.right ||
    event.clientY < rect.top ||
    event.clientY > rect.bottom
  )
}

function handlePointerDown(event: PointerEvent): void {
  const dialog = dialogRef.value
  if (!dialog || !props.closeOnBackdrop || 'closedBy' in HTMLDialogElement.prototype) return
  pressedOutside = isPointerOutside(event, dialog)
}

function handlePointerUp(event: PointerEvent): void {
  const dialog = dialogRef.value
  if (!dialog || !props.closeOnBackdrop || 'closedBy' in HTMLDialogElement.prototype) return
  if (pressedOutside && isPointerOutside(event, dialog)) {
    requestClose()
  }
  pressedOutside = false
}

function bindPointerListeners(dlg: HTMLDialogElement | null): void {
  if (boundDialog && boundDialog !== dlg) {
    boundDialog.removeEventListener('pointerdown', handlePointerDown)
    boundDialog.removeEventListener('pointerup', handlePointerUp)
    boundDialog = null
  }
  if (dlg && boundDialog !== dlg) {
    dlg.addEventListener('pointerdown', handlePointerDown)
    dlg.addEventListener('pointerup', handlePointerUp)
    boundDialog = dlg
  }
}

function requestClose(): void {
  safeCloseDialog(dialogRef.value, 'close')
  emit('update:open', false)
  emit('close')
}

function handleNativeClose(): void {
  const dlg = dialogRef.value
  if (dlg) {
    dlg.returnValue = ''
  }
  if (props.open) {
    emit('update:open', false)
    emit('close')
  }
}

function handleNativeCancel(event: Event): void {
  if (!props.closeOnBackdrop) {
    event.preventDefault()
  }
}

function handleFallbackEscape(event: KeyboardEvent): void {
  if (hasNativeShowModal()) return
  if (props.open && props.closeOnBackdrop && event.key === 'Escape') {
    requestClose()
  }
}

watch(
  dialogRef,
  async (dlg) => {
    bindPointerListeners(dlg)
    if (dlg && props.open) {
      await nextTick()
      if (props.open && dialogRef.value === dlg) {
        safeShowModal(dlg)
      }
    }
  },
  { flush: 'post' }
)

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) {
      if (dialogRef.value) {
        safeCloseDialog(dialogRef.value)
      }
      return
    }
    await nextTick()
    if (!props.open) return
    const dlg = dialogRef.value
    if (dlg) {
      safeShowModal(dlg)
    }
  }
)

onMounted(() => {
  window.addEventListener('keydown', handleFallbackEscape)
  if (dialogRef.value && props.open) {
    bindPointerListeners(dialogRef.value)
    safeShowModal(dialogRef.value)
  }
})

onActivated(() => {
  void nextTick(() => {
    if (props.open && dialogRef.value && !dialogRef.value.open) {
      safeShowModal(dialogRef.value)
    }
  })
})

const OptionalTeleport = (
  tpProps: { enabled: boolean },
  { slots }: SetupContext
) => (tpProps.enabled ? h(Teleport as unknown as Component, { to: 'body' }, slots.default?.()) : slots.default?.())

onUnmounted(() => {
  window.removeEventListener('keydown', handleFallbackEscape)
  if (dialogRef.value) {
    safeCloseDialog(dialogRef.value)
  }
  bindPointerListeners(null)
})
</script>

<template>
  <OptionalTeleport :enabled="teleport">
    <dialog
      v-if="open || mountWhenClosed"
      ref="dialogRef"
      :data-testid="dialogTestId"
      class="bio-dialog"
      :class="[`size-${size}`, dialogClass]"
      :closedby="closeOnBackdrop ? 'any' : 'none'"
      :aria-labelledby="title || $slots.header ? headingId : undefined"
      @close="handleNativeClose"
      @cancel="handleNativeCancel"
    >
      <div v-if="open || mountWhenClosed" class="bio-dialog-surface" :class="surfaceClass">
        <header v-if="title || $slots.header || showCloseButton" class="bio-dialog-header">
          <div class="bio-dialog-heading">
            <slot name="header">
              <h1 v-if="title" :id="headingId" class="bio-dialog-title">{{ title }}</h1>
              <p v-if="subtitle" class="bio-dialog-subtitle">{{ subtitle }}</p>
            </slot>
          </div>
          <button
            v-if="showCloseButton"
            type="button"
            :data-testid="closeTestId"
            class="bio-dialog-close"
            aria-label="关闭弹窗"
            @click="requestClose"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </header>

        <div class="bio-dialog-body" :class="{ 'no-padding': !bodyPadding }">
          <slot />
        </div>

        <footer v-if="$slots.footer" class="bio-dialog-footer">
          <slot name="footer" />
        </footer>
      </div>
    </dialog>
  </OptionalTeleport>
</template>

<style scoped>
.bio-dialog {
  padding: 0;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-xl);
  background: var(--bg-card);
  color: var(--text-primary);
  margin: auto;
  max-height: min(88dvh, 860px);
  width: calc(100% - 32px);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
  box-sizing: border-box;
}
.bio-dialog[open] {
  display: flex;
  flex-direction: column;
}
.bio-dialog.size-sm { max-width: 440px; }
.bio-dialog.size-md { max-width: 560px; }
.bio-dialog.size-lg { max-width: 760px; }
.bio-dialog.size-xl { max-width: 980px; }
.bio-dialog.size-full { max-width: 1180px; max-height: 92dvh; }

.bio-dialog:modal {
  overscroll-behavior: contain;
}
.bio-dialog::backdrop {
  background: var(--backdrop-bg);
  backdrop-filter: var(--backdrop-blur);
  overflow: hidden;
  overscroll-behavior: contain;
}

.bio-dialog-surface {
  display: flex;
  flex-direction: column;
  min-height: 0;
  max-height: inherit;
  width: 100%;
  box-sizing: border-box;
}
.bio-dialog-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-card);
  flex-shrink: 0;
}
.bio-dialog-heading {
  min-width: 0;
  flex: 1;
}
.bio-dialog-title {
  margin: 0;
  font-size: 1rem;
  font-weight: 700;
  color: var(--text-strong);
  letter-spacing: -0.01em;
  line-height: 1.35;
}
.bio-dialog-subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.45;
}
.bio-dialog-close {
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color var(--bio-transition-fast), border-color var(--bio-transition-fast), color var(--bio-transition-fast);
}
.bio-dialog-close:hover {
  background: var(--bg-subtle);
  border-color: var(--border-color);
  color: var(--text-strong);
}
.bio-dialog-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 18px 20px;
  box-sizing: border-box;
}
.bio-dialog-body.no-padding {
  padding: 0;
}
.bio-dialog-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 20px;
  border-top: 1px solid var(--border-color);
  background: var(--bg-surface);
  flex-shrink: 0;
}
</style>
