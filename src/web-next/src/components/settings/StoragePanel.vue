<script setup lang="ts">
import { useI18n } from '../../locales'
import StorageCategoryDetail from './StorageCategoryDetail.vue'
import { useStoragePanel } from './useStoragePanel'

const emit = defineEmits<{
  'navigate-panel': [panelId: string]
}>()

const { t } = useI18n()

const {
  overview,
  loadingOverview,
  isCleaning,
  viewMode,
  highlightedGroupId,
  statusAnnouncement,
  activeCategoryId,
  loadingItems,
  categoryItems,
  categoryMeta,
  filterPreset,
  sortBy,
  sortOrder,
  searchQuery,
  selectedPaths,
  groupMetaMap,
  displayedTotalBytes,
  segments,
  cleanableCategories,
  protectedCategories,
  selectableItems,
  selectedCount,
  selectedBytes,
  allSelectableChecked,
  loadOverview,
  openCategory,
  closeCategory,
  applySortOption,
  setFilterPreset,
  triggerSearch,
  toggleItemSelection,
  toggleSelectAll,
  handleCleanCache,
  handleDeleteSelected,
  handleOpenDir,
  formatBytes,
  formatTimestamp,
} = useStoragePanel()

function toggleHighlightGroup(groupId: string): void {
  highlightedGroupId.value = highlightedGroupId.value === groupId ? null : groupId
}

function openFirstCacheCategory(): void {
  const firstNonEmpty = cleanableCategories.value.find((c) => c.cleanable_safe && c.size_bytes > 0)
  const fallback = cleanableCategories.value.find((c) => c.cleanable_safe)
  const target = firstNonEmpty ?? fallback
  if (target) {
    openCategory(target.id)
  }
}
</script>

<template>
  <div class="panel storage-panel">
    <header class="panel-header">
      <div class="storage-header-row">
        <div>
          <h2>{{ t('storage.title') }}</h2>
          <p class="desc">{{ t('storage.subtitle') }}</p>
        </div>
        <div class="storage-header-actions">
          <button
            type="button"
            class="p-btn p-btn-outline storage-btn-sm"
            :disabled="loadingOverview || isCleaning"
            @click="loadOverview()"
          >
            {{ t('storage.rescan') }}
          </button>
        </div>
      </div>
    </header>

    <div role="status" aria-live="polite" class="visually-hidden">
      {{ statusAnnouncement }}
    </div>

    <div v-if="loadingOverview || isCleaning" class="storage-progress-wrap">
      <label for="storage-scan-progress" class="storage-progress-label">
        {{ isCleaning ? t('storage.cleaning') : t('storage.scanning') }}
      </label>
      <progress id="storage-scan-progress" class="storage-native-progress"></progress>
    </div>

    <!-- 二级明细视图 -->
    <StorageCategoryDetail
      v-if="activeCategoryId && categoryMeta"
      :category-name="categoryMeta.name"
      :category-description="categoryMeta.description"
      :group-color="categoryMeta.group_color"
      :rel-roots="categoryMeta.rel_roots"
      :total-bytes="categoryItems.reduce((sum, item) => sum + item.size_bytes, 0)"
      :items="categoryItems"
      :loading="loadingItems"
      :is-cleaning="isCleaning"
      :filter-preset="filterPreset"
      :sort-by="sortBy"
      :sort-order="sortOrder"
      :search-query="searchQuery"
      :selected-paths="selectedPaths"
      :selected-count="selectedCount"
      :selected-bytes="selectedBytes"
      :all-selectable-checked="allSelectableChecked"
      :selectable-count="selectableItems.length"
      :format-bytes="formatBytes"
      :format-timestamp="formatTimestamp"
      @back="closeCategory"
      @update:search-query="searchQuery = $event"
      @set-filter="setFilterPreset"
      @change-sort="applySortOption"
      @trigger-search="triggerSearch"
      @toggle-item="toggleItemSelection"
      @toggle-all="toggleSelectAll"
      @delete-selected="handleDeleteSelected"
      @open-dir="handleOpenDir"
    />

    <!-- 一级概览视图 -->
    <template v-else-if="overview">
      <!-- 顶部总览与彩色分段条 -->
      <section class="storage-hero-card" aria-labelledby="storage-overview-heading">
        <div class="storage-hero-top">
          <div>
            <div id="storage-overview-heading" class="storage-hero-kicker">
              {{ viewMode === 'all' ? t('storage.used_all_label') : t('storage.used_label') }}
            </div>
            <div class="storage-hero-size">{{ formatBytes(displayedTotalBytes) }}</div>
            <div class="storage-hero-sub">
              <span v-if="overview.total_file_count !== undefined">{{ t('storage.total_files', { files: overview.total_file_count }) }}</span>
              <span>{{ t('storage.cleanable_summary', { total: formatBytes(overview.cleanable_total_bytes), cache: formatBytes(overview.cleanable_cache_bytes) }) }}</span>
              <span>{{ t('storage.disk_summary', { total: formatBytes(overview.disk_total_bytes), free: formatBytes(overview.disk_free_bytes) }) }}</span>
              <span>{{ t('storage.scan_elapsed', { ms: overview.scan_duration_ms }) }}</span>
            </div>
          </div>

          <div class="storage-view-switch" role="group" :aria-label="t('storage.view_all')">
            <button
              type="button"
              data-testid="view-mode-all"
              class="storage-view-pill"
              :class="{ active: viewMode === 'all' }"
              @click="viewMode = 'all'"
            >
              {{ t('storage.view_all') }}
            </button>
            <button
              type="button"
              data-testid="view-mode-workspace"
              class="storage-view-pill"
              :class="{ active: viewMode === 'workspace' }"
              @click="viewMode = 'workspace'"
            >
              {{ t('storage.view_workspace') }}
            </button>
          </div>
        </div>

        <div class="storage-stacked-bar" role="region" :aria-label="t('storage.bar_aria')">
          <button
            v-for="seg in segments"
            :key="seg.id"
            type="button"
            class="storage-bar-segment"
            :class="{ highlighted: highlightedGroupId === seg.id }"
            :style="{ width: `${Math.max(seg.percent, 2)}%`, backgroundColor: seg.color }"
            :aria-label="`${seg.name} ${formatBytes(seg.sizeBytes)} (${seg.percent}%)`"
            :title="`${seg.name}: ${formatBytes(seg.sizeBytes)} (${seg.percent}%)`"
            @click="toggleHighlightGroup(seg.id)"
          ></button>
        </div>

        <div class="storage-legend">
          <button
            v-for="seg in segments"
            :key="`legend-${seg.id}`"
            type="button"
            class="storage-legend-item"
            :class="{ highlighted: highlightedGroupId === seg.id }"
            @click="toggleHighlightGroup(seg.id)"
          >
            <span class="storage-dot" :style="{ backgroundColor: seg.color }"></span>
            <span>{{ seg.name }}</span>
            <span class="storage-legend-val">{{ formatBytes(seg.sizeBytes) }}</span>
          </button>
        </div>
      </section>

      <!-- 微信/QQ 风格快捷清理缓存卡 -->
      <section class="storage-cache-card" aria-labelledby="storage-cache-heading">
        <div class="storage-cache-info">
          <div class="storage-cache-title-row">
            <h3 id="storage-cache-heading">{{ t('storage.cache_card_title') }}</h3>
            <span class="storage-cache-size-badge">{{ formatBytes(overview.cleanable_cache_bytes) }}</span>
          </div>
          <p class="storage-cache-desc">{{ t('storage.cache_card_desc') }}</p>
        </div>
        <div class="storage-cache-actions">
          <button
            type="button"
            class="p-btn p-btn-outline storage-btn-sm"
            :disabled="isCleaning"
            @click="openFirstCacheCategory"
          >
            {{ t('storage.view_cache_detail') }}
          </button>
          <button
            type="button"
            data-testid="clean-cache-btn"
            class="p-btn storage-btn-amber storage-btn-sm"
            :disabled="overview.cleanable_cache_bytes <= 0 || isCleaning"
            @click="handleCleanCache"
          >
            {{ isCleaning ? t('storage.cleaning') : t('storage.clean_cache_btn') }}
          </button>
        </div>
      </section>

      <!-- 可清理业务与结果分类 -->
      <section class="storage-list-card" aria-labelledby="storage-categories-heading">
        <div class="storage-section-head">
          <div>
            <h3 id="storage-categories-heading">{{ t('storage.categories_title') }}</h3>
            <p class="storage-section-sub">{{ t('storage.categories_subtitle') }}</p>
          </div>
        </div>

        <div class="storage-cat-list">
          <div
            v-for="cat in cleanableCategories"
            :key="cat.id"
            class="storage-cat-row"
            :class="{ highlighted: highlightedGroupId === cat.group_id }"
          >
            <div class="storage-cat-main">
              <div class="storage-cat-title-line">
                <span
                  class="storage-dot"
                  :style="{ backgroundColor: groupMetaMap[cat.group_id]?.color || '#64748b' }"
                ></span>
                <span class="storage-cat-name">{{ cat.name }}</span>
                <span v-if="cat.cleanable_safe" class="storage-cat-badge safe">
                  {{ groupMetaMap[cat.group_id]?.name }}
                </span>
                <span v-else-if="cat.is_reference_db" class="storage-cat-badge protected">
                  {{ t('storage.reference_db_badge') }}
                </span>
                <span v-else class="storage-cat-badge">
                  {{ groupMetaMap[cat.group_id]?.name }}
                </span>
              </div>
              <div class="storage-cat-desc">{{ cat.description }}</div>
            </div>

            <div class="storage-cat-right">
              <div class="storage-cat-metrics">
                <div class="storage-cat-size">{{ formatBytes(cat.size_bytes) }}</div>
                <div class="storage-cat-count">
                  {{ cat.item_count > 0 ? t('storage.item_count', { items: cat.item_count, files: cat.file_count }) : t('storage.empty_category') }}
                </div>
              </div>
              <button
                v-if="cat.is_reference_db"
                type="button"
                data-testid="goto-local-db-btn"
                class="p-btn p-btn-outline storage-btn-sm"
                @click="emit('navigate-panel', 'local-db')"
              >
                {{ t('storage.goto_local_db') }}
              </button>
              <button
                type="button"
                :data-testid="`manage-cat-${cat.id}`"
                class="p-btn p-btn-outline storage-btn-sm"
                :disabled="cat.item_count === 0"
                @click="openCategory(cat.id)"
              >
                {{ t('storage.manage_btn') }}
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 核心受保护数据区 -->
      <section class="storage-list-card" aria-labelledby="storage-protected-heading">
        <div class="storage-section-head">
          <div>
            <h3 id="storage-protected-heading">{{ t('storage.protected_title') }}</h3>
            <p class="storage-section-sub">{{ t('storage.protected_desc') }}</p>
          </div>
        </div>

        <div class="storage-cat-list">
          <div
            v-for="cat in protectedCategories"
            :key="cat.id"
            class="storage-cat-row"
            :class="{ highlighted: highlightedGroupId === cat.group_id }"
          >
            <div class="storage-cat-main">
              <div class="storage-cat-title-line">
                <span
                  class="storage-dot"
                  :style="{ backgroundColor: groupMetaMap[cat.group_id]?.color || '#94a3b8' }"
                ></span>
                <span class="storage-cat-name">{{ cat.name }}</span>
                <span class="storage-cat-badge protected">{{ t('storage.protected_badge') }}</span>
              </div>
              <div class="storage-cat-desc">{{ cat.description }}</div>
            </div>

            <div class="storage-cat-right">
              <div class="storage-cat-metrics">
                <div class="storage-cat-size">{{ formatBytes(cat.size_bytes) }}</div>
                <div class="storage-cat-count">
                  {{ t('storage.item_count', { items: cat.item_count, files: cat.file_count }) }}
                </div>
              </div>
              <button
                v-if="cat.is_reference_db"
                type="button"
                data-testid="goto-local-db-btn"
                class="p-btn p-btn-outline storage-btn-sm"
                @click="emit('navigate-panel', 'local-db')"
              >
                {{ t('storage.goto_local_db') }}
              </button>
              <button
                v-else
                type="button"
                class="p-btn p-btn-outline storage-btn-sm"
                @click="handleOpenDir(cat.rel_roots[0] || '')"
              >
                {{ t('storage.open_dir_btn') }}
              </button>
            </div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped src="./storagePanel.css"></style>
