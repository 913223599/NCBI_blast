<script setup lang="ts">
/**
 * BioEmptyState - 全站统一空状态 / 引导占位组件
 */
withDefaults(
  defineProps<{
    title: string
    description?: string
    compact?: boolean
    dashed?: boolean
    icon?: 'inbox' | 'search' | 'history' | 'alert' | 'loader' | 'document' | 'none'
  }>(),
  {
    description: '',
    compact: false,
    dashed: false,
    icon: 'inbox',
  }
)
</script>

<template>
  <div
    class="bio-empty-state"
    :class="{ 'is-compact': compact, 'is-dashed': dashed || compact }"
  >
    <div v-if="icon !== 'none' || $slots.icon" class="bio-empty-icon" aria-hidden="true">
      <slot name="icon">
        <svg v-if="icon === 'history'" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <circle cx="12" cy="12" r="9" />
          <polyline points="12 7 12 12 15 14" />
        </svg>
        <svg v-else-if="icon === 'search'" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <svg v-else-if="icon === 'alert'" width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <circle cx="12" cy="12" r="9" />
          <line x1="12" y1="8" x2="12" y2="12" />
          <line x1="12" y1="16" x2="12.01" y2="16" />
        </svg>
        <span v-else-if="icon === 'loader'" class="bio-empty-spinner" aria-hidden="true"></span>
        <svg v-else width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
          <polyline points="14 2 14 8 20 8" />
        </svg>
      </slot>
    </div>
    <p class="bio-empty-title">{{ title }}</p>
    <p v-if="description" class="bio-empty-desc">{{ description }}</p>
    <div v-if="$slots.actions" class="bio-empty-actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<style scoped>
.bio-empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 28px 16px;
  gap: 6px;
  color: var(--text-muted, #64748b);
  border-radius: var(--radius-md, 8px);
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
}
.bio-empty-state.is-dashed {
  background: var(--bg-surface, #f8fafc);
  border: 1px dashed #cbd5e1;
}
.bio-empty-state.is-compact {
  padding: 18px 12px;
  gap: 4px;
}
.bio-empty-icon {
  color: #94a3b8;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 2px;
}
.bio-empty-spinner {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  border: 2.5px solid #e2e8f0;
  border-top-color: #2563eb;
  animation: bio-spin 0.8s linear infinite;
}
.bio-empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary, #475569);
}
.bio-empty-state.is-compact .bio-empty-title {
  font-size: 12px;
}
.bio-empty-desc {
  margin: 0;
  font-size: 11.5px;
  color: #94a3b8;
  line-height: 1.5;
  max-width: 360px;
}
.bio-empty-actions {
  margin-top: 6px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: center;
}
</style>
