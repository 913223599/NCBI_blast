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
          {{ isCollapsed ? '展开' : '收起' }}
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
  background: var(--bg-card, #ffffff);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 10px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
}
.bio-card.is-compact {
  padding: 10px 12px;
  gap: 8px;
}
.bio-card.is-muted {
  background: var(--bg-surface, #f8fafc);
}
.bio-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  min-width: 0;
}
.bio-card:not(.is-collapsed) .bio-card-head {
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-light, #f1f5f9);
}
.bio-card-title-group {
  min-width: 0;
  flex: 1;
}
.bio-card-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 700;
  color: #0f172a;
}
.bio-card-sub {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: #64748b;
  line-height: 1.45;
}
.bio-card-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.bio-card-toggle {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #475569;
  font-size: 11px;
  font-weight: 600;
  padding: 3px 8px;
  border-radius: 5px;
  cursor: pointer;
}
.bio-card-toggle:hover {
  border-color: #93c5fd;
  color: #2563eb;
}
.bio-card-body {
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
}
</style>
