<script setup lang="ts">
/**
 * SendToMenu - 统一跨模块数据流转菜单
 * 根据传入的 Artifact 产物类型推荐或展示目标工作台，触发后写入 workflowBus 并跳转。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useAppStore } from '../../stores/app'
import {
  getRecommendedTargets,
  getWorkflowTargetMeta,
  useWorkflowBusStore,
  type ArtifactInput,
  type ArtifactRef,
  type WorkflowTargetModule,
} from '../../stores/workflowBus'

interface Props {
  artifact: ArtifactInput
  targets?: WorkflowTargetModule[]
  label?: string
  compact?: boolean
  disabled?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  targets: undefined,
  label: '发送至...',
  compact: false,
  disabled: false,
})

const emit = defineEmits<{
  (e: 'dispatched', target: WorkflowTargetModule, artifact: ArtifactRef): void
}>()

const workflowBus = useWorkflowBusStore()
const appStore = useAppStore()

const isOpen = ref(false)
const containerRef = ref<HTMLElement | null>(null)
const triggerRef = ref<HTMLButtonElement | null>(null)

const resolvedTargets = computed(() => {
  const list =
    props.targets && props.targets.length > 0
      ? props.targets
      : getRecommendedTargets(props.artifact.kind)
  return list.map((module) => getWorkflowTargetMeta(module))
})

function toggleMenu(): void {
  if (props.disabled || resolvedTargets.value.length === 0) return
  isOpen.value = !isOpen.value
}

function closeMenu(restoreFocus = false): void {
  if (!isOpen.value) return
  isOpen.value = false
  if (restoreFocus) {
    triggerRef.value?.focus()
  }
}

function handleSelect(target: WorkflowTargetModule): void {
  const meta = getWorkflowTargetMeta(target)
  isOpen.value = false
  const dispatched = workflowBus.dispatchTo(target, props.artifact)
  appStore.showNotification(`已将「${props.artifact.label}」发送至${meta.label}`, 'success')
  emit('dispatched', target, dispatched)
}

function handleOutsideClick(event: MouseEvent): void {
  if (!isOpen.value) return
  const targetNode = event.target as Node | null
  if (containerRef.value && targetNode && !containerRef.value.contains(targetNode)) {
    closeMenu(false)
  }
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && isOpen.value) {
    event.preventDefault()
    closeMenu(true)
  }
}

onMounted(() => {
  document.addEventListener('click', handleOutsideClick)
  document.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  document.removeEventListener('click', handleOutsideClick)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div ref="containerRef" class="send-to-menu" :class="{ 'is-compact': compact }">
    <button
      ref="triggerRef"
      type="button"
      class="send-to-trigger"
      :class="{ 'is-open': isOpen, 'is-compact': compact }"
      :disabled="disabled || resolvedTargets.length === 0"
      :aria-expanded="isOpen"
      aria-haspopup="menu"
      @click="toggleMenu"
    >
      <svg
        class="send-icon"
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M22 2L11 13" />
        <path d="M22 2L15 22L11 13L2 9L22 2Z" />
      </svg>
      <span class="trigger-label">{{ label }}</span>
      <svg
        class="chevron-icon"
        :class="{ rotated: isOpen }"
        width="12"
        height="12"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        aria-hidden="true"
      >
        <polyline points="6 9 12 15 18 9" />
      </svg>
    </button>

    <transition name="send-menu-fade">
      <div v-if="isOpen" class="send-to-popover" role="menu">
        <div class="popover-header">
          <span class="popover-title">选择目标工作台</span>
          <span class="popover-kind">{{ artifact.kind.toUpperCase() }}</span>
        </div>
        <div class="popover-list">
          <button
            v-for="item in resolvedTargets"
            :key="item.module"
            type="button"
            role="menuitem"
            class="send-to-item"
            @click="handleSelect(item.module)"
          >
            <span class="item-label">{{ item.label }}</span>
            <span class="item-group">{{ item.group }}</span>
          </button>
        </div>
      </div>
    </transition>
  </div>
</template>

<style scoped>
.send-to-menu {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.send-to-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 11px;
  border-radius: var(--radius-sm, 6px);
  border: 1px solid var(--border-color, #e2e8f0);
  background: var(--bg-card, #ffffff);
  color: var(--text-primary, #1e293b);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.send-to-trigger.is-compact {
  height: 26px;
  padding: 0 8px;
  font-size: 11.5px;
  gap: 4px;
}

.send-to-trigger:hover:not(:disabled) {
  border-color: var(--accent-blue, #2563eb);
  color: var(--accent-blue, #2563eb);
  background: #eff6ff;
}

.send-to-trigger.is-open {
  border-color: var(--accent-blue, #2563eb);
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.14);
}

.send-to-trigger:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.send-icon,
.chevron-icon {
  flex-shrink: 0;
}

.chevron-icon {
  transition: transform 0.15s ease;
}

.chevron-icon.rotated {
  transform: rotate(180deg);
}

.trigger-label {
  white-space: nowrap;
}

.send-to-popover {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  min-width: 230px;
  z-index: 1200;
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: var(--radius-md, 8px);
  box-shadow: var(--shadow-lg, 0 12px 28px rgba(15, 23, 42, 0.14));
  overflow: hidden;
}

.popover-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  background: var(--bg-surface, #f8fafc);
  border-bottom: 1px solid var(--border-color, #e2e8f0);
}

.popover-title {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-secondary, #475569);
}

.popover-kind {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  background: #dbeafe;
  color: #1d4ed8;
}

.popover-list {
  display: flex;
  flex-direction: column;
  max-height: 280px;
  overflow-y: auto;
  padding: 4px;
}

.send-to-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 7px 10px;
  border: none;
  border-radius: var(--radius-sm, 6px);
  background: transparent;
  color: var(--text-primary, #1e293b);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.send-to-item:hover {
  background: #eff6ff;
  color: var(--accent-blue, #2563eb);
}

.item-label {
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.item-group {
  font-size: 10.5px;
  color: var(--text-muted, #64748b);
  flex-shrink: 0;
}

.send-menu-fade-enter-active,
.send-menu-fade-leave-active {
  transition: opacity 0.12s ease, transform 0.12s ease;
}

.send-menu-fade-enter-from,
.send-menu-fade-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
</style>
