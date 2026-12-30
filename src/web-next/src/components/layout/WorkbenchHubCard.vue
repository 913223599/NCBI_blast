<script setup lang="ts">
/**
 * WorkbenchHubCard - 多功能工作台通用卡片组件
 * 统一提供语义 <button type="button">、向量图标插槽、标题、状态标签与两行描述截断，
 * 供 AnalysisView、FigureStudioView、OtherToolsView 与 StrainView 等卡片多功能页复用。
 */
withDefaults(
  defineProps<{
    title: string
    description: string
    status?: 'ready' | 'beta' | 'coming_soon'
    badge?: string
    accent?: 'blue' | 'teal' | 'indigo'
  }>(),
  {
    status: 'ready',
    badge: '',
    accent: 'blue',
  }
)

const emit = defineEmits<{
  (e: 'select'): void
}>()
</script>

<template>
  <button
    type="button"
    class="hub-tool-card"
    :class="[status, `accent-${accent}`]"
    :disabled="status === 'coming_soon'"
    @click="emit('select')"
  >
    <div class="hub-tool-icon">
      <slot name="icon" />
    </div>
    <div class="hub-tool-body">
      <div class="hub-tool-title-row">
        <h3>{{ title }}</h3>
        <span v-if="badge" class="hub-tool-badge">{{ badge }}</span>
        <span v-else-if="status !== 'ready'" :class="['hub-status-tag', status]">
          {{ status.toUpperCase() }}
        </span>
      </div>
      <p class="hub-tool-desc">{{ description }}</p>
      <slot name="footer" />
    </div>
  </button>
</template>

<style scoped>
.hub-tool-card {
  width: 100%;
  text-align: left;
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 12px;
  padding: 18px;
  cursor: pointer;
  transition: all 0.2s ease;
  display: flex;
  align-items: flex-start;
  gap: 16px;
  position: relative;
}

.hub-tool-card.accent-blue:hover:not(.coming_soon) {
  border-color: var(--bio-blue-500);
  background: var(--accent-blue-soft);
  box-shadow: 0 4px 12px rgba(59, 130, 246, 0.08);
  transform: translateY(-2px);
}

.hub-tool-card.accent-teal:hover:not(.coming_soon) {
  border-color: var(--tone-teal-accent);
  background: var(--tone-teal-bg);
  box-shadow: 0 4px 12px rgba(13, 148, 136, 0.08);
  transform: translateY(-2px);
}

.hub-tool-card.accent-indigo:hover:not(.coming_soon) {
  border-color: var(--bio-indigo-600);
  background: var(--bio-indigo-50);
  box-shadow: 0 4px 12px rgba(79, 70, 229, 0.08);
  transform: translateY(-2px);
}

.hub-tool-icon {
  width: 44px;
  height: 44px;
  background: var(--bg-surface);
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  border: 1px solid var(--border-color);
}

.hub-tool-body {
  flex: 1;
  min-width: 0;
}

.hub-tool-title-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.hub-tool-title-row h3 {
  margin: 0;
  font-size: 15px;
  color: var(--text-primary);
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.hub-tool-badge {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--accent-blue-soft);
  color: var(--accent-blue-hover);
  font-weight: 600;
  flex-shrink: 0;
}

.hub-status-tag {
  font-size: 9px;
  padding: 1px 4px;
  border-radius: 3px;
  font-weight: 700;
  flex-shrink: 0;
}

.hub-status-tag.beta {
  background: var(--bio-orange-50);
  color: var(--bio-orange-600);
}

.hub-status-tag.coming_soon {
  background: var(--bg-subtle);
  color: var(--text-subtle);
}

.hub-tool-desc {
  margin: 0;
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.45;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.hub-tool-card.coming_soon {
  opacity: 0.6;
  cursor: not-allowed;
  background: var(--bg-surface);
}
</style>
