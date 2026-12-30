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
  padding: 32px 20px;
  gap: 8px;
  color: var(--text-muted);
  border-radius: var(--radius-lg);
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
}
.bio-empty-state.is-dashed {
  background: linear-gradient(180deg, var(--surface-card) 0%, var(--surface-subtle) 100%);
  border: 1px dashed var(--border-strong);
}
.bio-empty-state.is-compact {
  padding: 20px 14px;
  gap: 6px;
}
.bio-empty-icon {
  width: 48px;
  height: 48px;
  border-radius: var(--radius-lg);
  background: var(--surface-muted);
  border: 1px solid var(--border-subtle);
  color: var(--text-faint);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 4px;
  box-shadow: var(--shadow-xs);
}
.bio-empty-state.is-compact .bio-empty-icon {
  width: 38px;
  height: 38px;
  border-radius: var(--radius-md);
}
.bio-empty-spinner {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: 2.5px solid var(--border-default);
  border-top-color: var(--accent-blue);
  animation: bio-spin 0.8s linear infinite;
}
.bio-empty-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-secondary);
  line-height: 1.4;
}
.bio-empty-state.is-compact .bio-empty-title {
  font-size: 12.5px;
}
.bio-empty-desc {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.55;
  max-width: 380px;
}
.bio-empty-actions {
  margin-top: 8px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: center;
}
</style>
