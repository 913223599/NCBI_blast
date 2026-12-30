<script setup lang="ts">
/**
 * AnalysisWorkbenchShell - 桌面端双栏分析/组装工作台统一壳组件
 * 统一提供：
 * - sticky（适应 AnalysisView 滚动）与 full（适应 AssemblyView 全高双栏独立滚动）两种布局模式
 * - 左侧历史任务侧边栏 + 排队徽章 + 新建按钮 + #sidebar-extra 实时条插槽
 * - 右侧标准错误横幅 + 5 态（setup / queued / running / results / failed）互斥调度渲染
 */
import { BioAlertBanner } from '../ui'

const props = withDefaults(
  defineProps<{
    layoutMode?: 'sticky' | 'full'
    sidebarTitle: string
    sidebarWidth?: number
    queueCount?: number
    queueCountText?: string
    queueCountTitle?: string
    newButtonLabel?: string
    newButtonTitle?: string
    workspaceAriaLabel?: string
    error?: string | null
    viewState: 'setup' | 'queued' | 'running' | 'results' | 'failed'
    stateKey?: string
    failedTitle?: string
    failedMessage?: string
    failedRetryLabel?: string
    isCancelled?: boolean
    compact?: boolean
  }>(),
  {
    layoutMode: 'sticky',
    sidebarWidth: 290,
    queueCount: 0,
    queueCountText: '',
    queueCountTitle: '',
    newButtonLabel: '新建',
    newButtonTitle: '',
    workspaceAriaLabel: '分析工作区',
    error: null,
    stateKey: '',
    failedTitle: '任务状态: 执行失败',
    failedMessage: '',
    failedRetryLabel: '返回重新配置',
    isCancelled: false,
    compact: false,
  }
)

const emit = defineEmits<{
  (e: 'new-task'): void
  (e: 'retry'): void
}>()
</script>

<template>
  <div
    class="wb-shell-container"
    :class="[`mode-${props.layoutMode}`, { 'is-compact': props.compact }]"
  >
    <div class="wb-shell-layout">
      <!-- 1. 左侧历史与队列状态栏 -->
      <aside class="wb-shell-sidebar" :style="{ width: `${props.sidebarWidth}px` }">
        <div class="wb-sidebar-top">
          <div class="wb-sidebar-title">
            <slot name="sidebar-icon">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
                <path d="M12 8v4l3 3m6-3a9 9 0 1 1-18 0 9 9 0 0 1 18 0z" />
              </svg>
            </slot>
            <span class="wb-sidebar-title-text" :title="props.sidebarTitle">{{ props.sidebarTitle }}</span>
          </div>
          <div class="wb-sidebar-actions">
            <span
              v-if="props.queueCount > 0"
              class="queue-counter-tag"
              :title="props.queueCountTitle || undefined"
            >
              {{ props.queueCountText || `排队中 ${props.queueCount}` }}
            </span>
            <button
              type="button"
              class="new-task-btn"
              :title="props.newButtonTitle || undefined"
              @click="emit('new-task')"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                <line x1="12" y1="5" x2="12" y2="19" />
                <line x1="5" y1="12" x2="19" y2="12" />
              </svg>
              <span>{{ props.newButtonLabel }}</span>
            </button>
          </div>
        </div>

        <slot name="sidebar-extra" />

        <div class="wb-sidebar-list">
          <slot name="sidebar" />
        </div>
      </aside>

      <!-- 2. 右侧主工作区 (5 态严格互斥调度) -->
      <section class="wb-shell-main" :aria-label="props.workspaceAriaLabel">
        <transition name="wb-slide-fade">
          <BioAlertBanner
            v-if="props.error"
            tone="error"
            :message="props.error"
          />
        </transition>

        <section v-if="props.viewState === 'setup'" key="setup-panel" class="wb-section-pane">
          <slot name="setup" />
        </section>

        <section
          v-else-if="props.viewState === 'queued'"
          :key="`queued-${props.stateKey}`"
          class="wb-section-pane"
        >
          <slot name="queued" />
        </section>

        <section
          v-else-if="props.viewState === 'running'"
          :key="`running-${props.stateKey}`"
          class="wb-section-pane"
        >
          <slot name="running" />
        </section>

        <section
          v-else-if="props.viewState === 'results'"
          :key="`results-${props.stateKey}`"
          class="wb-section-pane"
        >
          <slot name="results" />
        </section>

        <section
          v-else
          :key="`failed-${props.stateKey}`"
          class="wb-section-pane"
        >
          <slot name="failed">
            <div class="status-box">
              <div class="status-box-content">
                <div class="status-icon" :class="props.isCancelled ? 'cancelled' : 'failed'">
                  <svg v-if="!props.isCancelled" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <circle cx="12" cy="12" r="10" />
                    <line x1="15" y1="9" x2="9" y2="15" />
                    <line x1="9" y1="9" x2="15" y2="15" />
                  </svg>
                  <svg v-else width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <circle cx="12" cy="12" r="10" />
                    <line x1="12" y1="8" x2="12" y2="12" />
                    <line x1="12" y1="16" x2="12.01" y2="16" />
                  </svg>
                </div>
                <h3>{{ props.failedTitle }}</h3>
                <p>{{ props.failedMessage }}</p>
                <button type="button" class="retry-btn" @click="emit('retry')">
                  {{ props.failedRetryLabel }}
                </button>
              </div>
            </div>
          </slot>
        </section>
      </section>
    </div>
  </div>
</template>

<style scoped>
/* 1. Sticky 布局模式（默认适配 AnalysisView 子模块） */
.wb-shell-container.mode-sticky {
  width: 100%;
  padding: 20px 24px;
  box-sizing: border-box;
}

.wb-shell-container.mode-sticky.is-compact {
  padding: 12px 16px 24px 16px;
}

.wb-shell-container.mode-sticky .wb-shell-layout {
  display: flex;
  gap: 20px;
  align-items: flex-start;
}

.wb-shell-container.mode-sticky.is-compact .wb-shell-layout {
  gap: 12px;
}

.wb-shell-container.mode-sticky .wb-shell-sidebar {
  flex-shrink: 0;
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-color);
  padding: 16px 14px;
  position: sticky;
  top: 10px;
  max-height: calc(100vh - 140px);
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-xs);
}

.wb-shell-container.mode-sticky.is-compact .wb-shell-sidebar {
  border-radius: var(--radius-xl);
  padding: 10px;
  top: 14px;
}

.wb-shell-container.mode-sticky .wb-sidebar-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding: 0 2px;
}

.wb-shell-container.mode-sticky .wb-sidebar-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.wb-shell-container.mode-sticky .wb-shell-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

/* 2. Full 全高双栏独立滚动模式（适配 AssemblyView） */
.wb-shell-container.mode-full {
  display: flex;
  flex-direction: column;
  height: 100%;
  width: 100%;
  background: var(--bg-surface);
  overflow: hidden;
}

.wb-shell-container.mode-full .wb-shell-layout {
  display: flex;
  flex: 1;
  height: 100%;
  overflow: hidden;
}

.wb-shell-container.mode-full .wb-shell-sidebar {
  flex-shrink: 0;
  background: var(--bg-card);
  border-right: 1px solid var(--border-color);
  display: flex;
  flex-direction: column;
  height: 100%;
}

.wb-shell-container.mode-full .wb-sidebar-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-light);
}

.wb-shell-container.mode-full .wb-sidebar-list {
  flex: 1;
  overflow: hidden;
}

.wb-shell-container.mode-full .wb-shell-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow-y: auto;
  padding: 24px;
  gap: 16px;
  box-sizing: border-box;
  position: relative;
  scrollbar-color: var(--scrollbar-thumb) transparent;
  scrollbar-width: thin;
}

/* 共享顶部组件样式 */
.wb-sidebar-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-weight: 700;
  color: var(--text-primary);
  font-size: 14px;
  flex: 1 0 auto;
  max-width: 100%;
  min-width: 0;
}

.wb-sidebar-title :deep(svg) {
  flex-shrink: 0;
}

.wb-sidebar-title-text {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.wb-sidebar-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  flex-shrink: 0;
  margin-left: auto;
}

.queue-counter-tag {
  font-size: 11px;
  background: var(--status-running-bg);
  color: var(--status-running-fg);
  font-weight: 700;
  padding: 1px 6px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--status-running-border);
  white-space: nowrap;
}

.mode-full .queue-counter-tag {
  background: var(--status-queued-bg);
  color: var(--status-queued-fg);
  border-color: var(--status-queued-border);
}

.new-task-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: var(--accent-blue-soft);
  border: 1px solid var(--accent-blue-border);
  color: var(--accent-blue);
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
  transition: background-color var(--bio-transition-fast), color var(--bio-transition-fast), border-color var(--bio-transition-fast);
}

.new-task-btn:hover {
  background: var(--accent-blue);
  color: var(--bio-white);
  border-color: var(--accent-blue);
}

.wb-section-pane {
  display: flex;
  flex-direction: column;
  gap: 16px;
  width: 100%;
}

.status-box {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  padding: 40px 20px;
  text-align: center;
}

.status-box-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  max-width: 440px;
  margin: 0 auto;
}

.status-icon {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.status-icon.failed {
  background: var(--status-failed-bg);
  color: var(--status-failed-fg);
}

.status-icon.cancelled {
  background: var(--status-cancelled-bg);
  color: var(--status-cancelled-fg);
}

.status-box h3 {
  margin: 0;
  color: var(--text-primary);
  font-size: 16px;
}

.status-box p {
  margin: 0;
  color: var(--text-muted);
  font-size: 13px;
}

.retry-btn {
  margin-top: 10px;
  background: var(--accent-blue);
  color: var(--bio-white);
  border: none;
  padding: 8px 18px;
  border-radius: var(--radius-sm);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: var(--shadow-primary-btn);
  transition: background-color var(--bio-transition-fast);
}

.retry-btn:hover {
  background: var(--accent-blue-hover);
}

.wb-slide-fade-enter-active,
.wb-slide-fade-leave-active {
  transition: all 0.25s ease-out;
}

.wb-slide-fade-enter-from,
.wb-slide-fade-leave-to {
  transform: translateY(-8px);
  opacity: 0;
}

@media (max-width: 960px) {
  .wb-shell-container.mode-sticky .wb-shell-layout {
    flex-direction: column;
  }
  .wb-shell-container.mode-sticky .wb-shell-sidebar {
    width: 100% !important;
    position: static;
    max-height: none;
  }
}
</style>
