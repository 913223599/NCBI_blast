<script setup lang="ts">
/**
 * WorkbenchHistoryList - 分析工作台左侧历史记录通用列表容器
 * 提供一致的搜索框、时间排序切换、刷新按钮、加载态、空状态（BioEmptyState）
 * 及防压扁卡片滚动容器。
 */
import BioEmptyState from '../ui/BioEmptyState.vue'

withDefaults(
  defineProps<{
    count?: number
    countLabel?: string
    search?: string
    showSearch?: boolean
    searchPlaceholder?: string
    showSort?: boolean
    sortOrder?: 'asc' | 'desc'
    sortAscLabel?: string
    sortDescLabel?: string
    showRefresh?: boolean
    isLoading?: boolean
    loadingText?: string
    emptyTitle?: string
    emptyDescription?: string
  }>(),
  {
    count: 0,
    countLabel: '',
    search: '',
    showSearch: false,
    searchPlaceholder: '搜索历史记录...',
    showSort: false,
    sortOrder: 'desc',
    sortAscLabel: '发生先后',
    sortDescLabel: '最新优先',
    showRefresh: true,
    isLoading: false,
    loadingText: '载入中...',
    emptyTitle: '暂无历史记录',
    emptyDescription: '',
  }
)

const emit = defineEmits<{
  (e: 'update:search', value: string): void
  (e: 'toggle-sort'): void
  (e: 'refresh'): void
}>()
</script>

<template>
  <div class="wb-history-list-root">
    <div v-if="countLabel || showSort || showRefresh || $slots['toolbar-actions']" class="wb-hl-topbar">
      <span v-if="countLabel" class="wb-hl-count">{{ countLabel }}</span>
      <span v-else class="wb-hl-count">共 {{ count }} 条记录</span>

      <div class="wb-hl-tools">
        <slot name="toolbar-actions" />
        <button
          v-if="showSort"
          type="button"
          data-testid="wb-history-sort-btn"
          class="wb-hl-btn"
          :title="sortOrder === 'desc' ? '当前：最新优先，点击切换最早优先' : '当前：发生先后，点击切换最新优先'"
          @click="emit('toggle-sort')"
        >
          {{ sortOrder === 'desc' ? sortDescLabel : sortAscLabel }}
        </button>
        <button
          v-if="showRefresh"
          type="button"
          data-testid="wb-history-refresh-btn"
          class="wb-hl-icon-btn"
          :class="{ 'is-spinning': isLoading }"
          title="刷新列表"
          @click="emit('refresh')"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M23 4v6h-6M1 20v-6h6" />
            <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
          </svg>
        </button>
      </div>
    </div>

    <div v-if="showSearch" class="wb-hl-search-row">
      <input
        :value="search"
        type="text"
        class="wb-hl-search"
        :placeholder="searchPlaceholder"
        @input="emit('update:search', ($event.target as HTMLInputElement).value)"
      />
    </div>

    <slot name="banner" />

    <div v-if="isLoading && count === 0" class="wb-hl-loading">
      <span class="wb-hl-spinner" aria-hidden="true"></span>
      <span>{{ loadingText }}</span>
    </div>

    <BioEmptyState
      v-else-if="count === 0"
      :title="emptyTitle"
      :description="emptyDescription"
      :compact="true"
      icon="history"
    />

    <div v-else class="wb-hl-scroll">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.wb-history-list-root {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
}
.wb-hl-topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  flex-shrink: 0;
  min-width: 0;
}
.wb-hl-count {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  white-space: nowrap;
}
.wb-hl-tools {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.wb-hl-btn,
.wb-hl-icon-btn {
  height: 26px;
  padding: 0 7px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--bio-transition-fast), color var(--bio-transition-fast), background-color var(--bio-transition-fast);
}
.wb-hl-icon-btn {
  width: 26px;
  padding: 0;
}
.wb-hl-btn:hover,
.wb-hl-icon-btn:hover {
  border-color: var(--bio-blue-300);
  color: var(--accent-blue);
  background: var(--accent-blue-soft);
}
.wb-hl-icon-btn.is-spinning svg {
  animation: bio-spin 0.8s linear infinite;
}
.wb-hl-search-row {
  display: flex;
  min-width: 0;
  flex-shrink: 0;
}
.wb-hl-search {
  width: 100%;
  min-width: 0;
  height: 30px;
  padding: 0 9px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--text-strong);
  background: var(--bg-card);
  box-sizing: border-box;
  transition: border-color var(--bio-transition-fast), box-shadow var(--bio-transition-fast);
}
.wb-hl-search:focus {
  outline: none;
  border-color: var(--accent-blue);
  box-shadow: var(--shadow-focus);
}
.wb-hl-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 20px 10px;
  color: var(--text-muted);
  font-size: 12px;
}
.wb-hl-spinner {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid var(--border-strong);
  border-top-color: var(--accent-blue);
  animation: bio-spin 0.8s linear infinite;
}
.wb-hl-scroll {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
}
</style>
