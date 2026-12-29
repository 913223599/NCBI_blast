<script setup lang="ts">
/**
 * BioAlertBanner - 全站统一信息 / 告警 / 错误 / 成功横幅原语
 */
import { computed } from 'vue'

export type BioAlertTone = 'info' | 'warning' | 'error' | 'success'

const props = withDefaults(
  defineProps<{
    tone?: BioAlertTone
    title?: string
    message?: string
    dismissible?: boolean
    compact?: boolean
  }>(),
  {
    tone: 'info',
    title: '',
    message: '',
    dismissible: false,
    compact: false,
  }
)

const emit = defineEmits<{
  (e: 'dismiss'): void
}>()

const ariaRole = computed(() =>
  props.tone === 'error' || props.tone === 'warning' ? 'alert' : 'status'
)
</script>

<template>
  <div
    class="bio-alert-banner"
    :class="[`tone-${tone}`, { 'is-compact': compact }]"
    :role="ariaRole"
  >
    <span class="bio-alert-icon" aria-hidden="true">
      <svg v-if="tone === 'success'" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4">
        <polyline points="20 6 9 17 4 12" />
      </svg>
      <svg v-else-if="tone === 'error'" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
        <circle cx="12" cy="12" r="10" />
        <line x1="15" y1="9" x2="9" y2="15" />
        <line x1="9" y1="9" x2="15" y2="15" />
      </svg>
      <svg v-else width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
    </span>

    <div class="bio-alert-content">
      <strong v-if="title" class="bio-alert-title">{{ title }}</strong>
      <div class="bio-alert-body">
        <slot>{{ message }}</slot>
      </div>
    </div>

    <div v-if="$slots.actions" class="bio-alert-actions">
      <slot name="actions" />
    </div>

    <button
      v-if="dismissible"
      type="button"
      class="bio-alert-close"
      aria-label="关闭提示"
      @click="emit('dismiss')"
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
        <line x1="18" y1="6" x2="6" y2="18" />
        <line x1="6" y1="6" x2="18" y2="18" />
      </svg>
    </button>
  </div>
</template>

<style scoped>
.bio-alert-banner {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border-radius: var(--radius-md, 8px);
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1e40af;
  font-size: 12px;
  line-height: 1.5;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.bio-alert-banner.is-compact {
  padding: 7px 10px;
  font-size: 11.5px;
}
.bio-alert-banner.tone-warning {
  background: #fffbeb;
  border-color: #fde68a;
  color: #92400e;
}
.bio-alert-banner.tone-error {
  background: #fef2f2;
  border-color: #fecaca;
  color: #b91c1c;
}
.bio-alert-banner.tone-success {
  background: #f0fdf4;
  border-color: #bbf7d0;
  color: #166534;
}
.bio-alert-icon {
  display: inline-flex;
  align-items: center;
  margin-top: 1px;
  flex-shrink: 0;
}
.bio-alert-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.bio-alert-title {
  font-weight: 700;
}
.bio-alert-body {
  word-break: break-word;
}
.bio-alert-body :deep(p) {
  margin: 0;
}
.bio-alert-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.bio-alert-close {
  border: none;
  background: transparent;
  color: currentColor;
  opacity: 0.7;
  width: 22px;
  height: 22px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
}
.bio-alert-close:hover {
  opacity: 1;
  background: rgba(15, 23, 42, 0.08);
}
</style>
