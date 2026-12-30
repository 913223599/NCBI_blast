<script setup lang="ts">
/**
 * WorkbenchHubLayout - 多模块工作台可复用布局骨架
 * 统一封装顶栏标题/副标题、附加动作插槽、数量统计徽章、返回列表按钮、
 * 响应式工具卡片网格与具体工具工作区切换容器；子工具激活时自动收敛为紧凑瘦身条。
 */
import { computed } from 'vue'
import { useI18n } from '../../locales'

const { t } = useI18n()

const props = withDefaults(
  defineProps<{
    title: string
    subtitle: string
    active: boolean
    activeTitle?: string
    statLabel?: string
    statValue?: number | string
    backLabel?: string
    accent?: 'blue' | 'teal'
    gridMinWidth?: string
    lockWorkspaceHeight?: boolean
  }>(),
  {
    activeTitle: '',
    statLabel: '',
    statValue: '',
    backLabel: '',
    accent: 'blue',
    gridMinWidth: '300px',
    lockWorkspaceHeight: false,
  }
)

const resolvedStatLabel = computed(() => props.statLabel || t('common.available_tools'))
const resolvedBackLabel = computed(() => props.backLabel || t('common.back_to_list'))
const resolvedActiveTitle = computed(() => props.activeTitle || props.title)

const emit = defineEmits<{
  (e: 'back'): void
}>()
</script>

<template>
  <div class="hub-container" :class="`accent-${accent}`">
    <header v-if="!active" class="hub-header">
      <div class="header-content">
        <h1>{{ title }}</h1>
        <p>{{ subtitle }}</p>
      </div>

      <div class="header-actions-bar">
        <slot name="header-extra" />

        <div v-if="statValue !== ''" class="header-stats">
          <div class="stat-badge">
            <span class="label">{{ resolvedStatLabel }}</span>
            <span class="value">{{ statValue }}</span>
          </div>
        </div>
      </div>
    </header>

    <header v-else class="hub-header compact">
      <div class="compact-left">
        <button type="button" class="back-btn" @click="emit('back')">
          &larr; {{ resolvedBackLabel }}
        </button>
        <span class="compact-tool-title">{{ resolvedActiveTitle }}</span>
      </div>

      <div class="header-actions-bar">
        <slot name="header-active-actions" />
        <slot name="header-extra" />
      </div>
    </header>

    <div class="hub-content">
      <div
        v-if="!active"
        class="tools-grid"
        :style="{ gridTemplateColumns: `repeat(auto-fill, minmax(${gridMinWidth}, 1fr))` }"
      >
        <slot name="grid" />
      </div>

      <div v-else class="tool-workspace" :class="{ 'is-locked': lockWorkspaceHeight }">
        <slot name="workspace" />
      </div>
    </div>
  </div>
</template>

<style scoped>
.hub-container {
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg-surface);
}

.hub-header {
  padding: 12px 24px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-color);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
}

.hub-header.compact {
  padding: 5px 14px;
  min-height: 38px;
  background: var(--bg-surface);
}

.compact-left {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.compact-tool-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.header-content h1 {
  margin: 0;
  font-size: 18px;
  color: var(--text-primary);
  letter-spacing: -0.4px;
}

.header-content p {
  margin: 2px 0 0;
  color: var(--text-muted);
  font-size: 12px;
}

.header-actions-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.stat-badge {
  display: flex;
  align-items: center;
  gap: 6px;
  background: var(--bg-subtle);
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
}

.stat-badge .label {
  color: var(--text-muted);
}

.accent-blue .stat-badge .value {
  color: var(--accent-blue);
  font-weight: 700;
}

.accent-teal .stat-badge .value {
  color: var(--bio-teal-700);
  font-weight: 700;
}

.back-btn {
  background: var(--bg-subtle);
  border: 1px solid var(--border-strong);
  padding: 5px 12px;
  border-radius: 6px;
  color: var(--bio-slate-700);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
  transition: all 0.2s;
}

.back-btn:hover {
  background: var(--border-color);
  color: var(--text-strong);
}

.hub-content {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.tools-grid {
  flex: 1;
  min-height: 0;
  display: grid;
  gap: 14px;
  padding: 16px 20px;
  overflow-y: auto;
  align-content: start;
}

.tool-workspace {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 0;
  overflow-y: auto;
}

.tool-workspace.is-locked {
  overflow: hidden;
}
</style>
