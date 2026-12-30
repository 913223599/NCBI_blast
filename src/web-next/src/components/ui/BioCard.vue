<script setup lang="ts">
/**
 * BioCard - 全站统一分区卡片容器（含标题/副标题/操作槽、可选折叠与防溢出护栏）
 */
import { ref } from 'vue'

const props = withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    compact?: boolean
    collapsible?: boolean
    defaultCollapsed?: boolean
    muted?: boolean
    toggleClass?: string
  }>(),
  {
    title: '',
    subtitle: '',
    compact: false,
    collapsible: false,
    defaultCollapsed: false,
    muted: false,
    toggleClass: '',
  }
)

const isCollapsed = ref(props.collapsible && props.defaultCollapsed)

function toggleCollapsed(): void {
  if (!props.collapsible) return
  isCollapsed.value = !isCollapsed.value
}
</script>

<template>
  <section
    class="bio-card"
    :class="{ 'is-compact': compact, 'is-muted': muted, 'is-collapsed': isCollapsed }"
  >
    <header v-if="title || subtitle || $slots.header || $slots.actions || collapsible" class="bio-card-head">
      <div class="bio-card-title-group">
        <slot name="header">
          <h3 v-if="title" class="bio-card-title">{{ title }}</h3>
          <p v-if="subtitle" class="bio-card-sub">{{ subtitle }}</p>
        </slot>
      </div>
      <div class="bio-card-actions">
        <slot name="actions" />
        <button
          v-if="collapsible"
          type="button"
          class="bio-card-toggle"
          :class="toggleClass"
          :aria-expanded="!isCollapsed"
          @click="toggleCollapsed"
        >
          <span>{{ isCollapsed ? '展开' : '收起' }}</span>
          <svg
            class="bio-card-chevron"
            :class="{ 'is-open': !isCollapsed }"
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.4"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>
      </div>
    </header>

    <div v-if="!isCollapsed" class="bio-card-body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.bio-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  padding: 15px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
  box-shadow: var(--shadow-xs);
  transition: border-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.bio-card.is-compact {
  padding: 11px 14px;
  gap: 8px;
}
.bio-card.is-muted {
  background: var(--bg-surface);
  box-shadow: none;
}
.bio-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}
.bio-card:not(.is-collapsed) .bio-card-head {
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border-light);
}
.bio-card-title-group {
  min-width: 0;
  flex: 1;
}
.bio-card-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--text-strong);
  letter-spacing: -0.01em;
}
.bio-card-sub {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.45;
}
.bio-card-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.bio-card-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: background-color var(--bio-transition-fast), border-color var(--bio-transition-fast), color var(--bio-transition-fast);
}
.bio-card-toggle:hover {
  background: var(--tone-info-bg);
  border-color: var(--bio-blue-300);
  color: var(--accent-blue);
}
.bio-card-chevron {
  transition: transform var(--bio-transition-fast);
}
.bio-card-chevron.is-open {
  transform: rotate(180deg);
}
.bio-card-body {
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
}
</style>
