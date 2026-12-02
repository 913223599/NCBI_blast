import { computed, onMounted, onUnmounted, ref } from 'vue'
import { getBridge, onEvent } from '../../bridge'
import type {
  StorageCategorySummary,
  StorageCleanResult,
  StorageGroupSummary,
  StorageItemEntry,
  StorageOverviewResponse,
} from '../../bridge/domains/storage'
import { useConfirmDialog } from '../../composables/useConfirmDialog'
import { useI18n } from '../../locales'
import { useAppStore } from '../../stores/app'
import { createLogger } from '../../utils/logger'

const log = createLogger('Settings:StoragePanel')

export type StorageViewMode = 'workspace' | 'all'
export type StorageSortField = 'size' | 'mtime' | 'name'
export type StorageSortOrder = 'asc' | 'desc'
export type StorageFilterPreset = 'all' | '7d' | '30d' | '100mb'

export interface StorageSegmentItem {
  id: string
  name: string
  color: string
  sizeBytes: number
  percent: number
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let idx = 0
  let val = bytes
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx++
  }
  if (idx === 0) return `${Math.round(val)} B`
  return `${val.toFixed(2)} ${units[idx]}`
}

export function formatTimestamp(epochSec: number): string {
  if (!epochSec || epochSec <= 0) return '--'
  const dt = new Date(epochSec * 1000)
  const y = dt.getFullYear()
  const m = String(dt.getMonth() + 1).padStart(2, '0')
  const d = String(dt.getDate()).padStart(2, '0')
  const hh = String(dt.getHours()).padStart(2, '0')
  const mm = String(dt.getMinutes()).padStart(2, '0')
  return `${y}-${m}-${d} ${hh}:${mm}`
}

export function useStoragePanel() {
  const appStore = useAppStore()
  const confirmDialog = useConfirmDialog()
  const { t } = useI18n()

  const overview = ref<StorageOverviewResponse | null>(null)
  const loadingOverview = ref(false)
  const isCleaning = ref(false)
  const viewMode = ref<StorageViewMode>('all')
  const highlightedGroupId = ref<string | null>(null)
  const statusAnnouncement = ref('')

  // 下钻分类明细状态
  const activeCategoryId = ref<string | null>(null)
  const loadingItems = ref(false)
  const categoryItems = ref<StorageItemEntry[]>([])
  const categoryMeta = ref<{
    id: string
    name: string
    description: string
    group_name: string
    group_color: string
    rel_roots: string[]
    cleanable: boolean
  } | null>(null)

  const filterPreset = ref<StorageFilterPreset>('all')
  const sortBy = ref<StorageSortField>('size')
  const sortOrder = ref<StorageSortOrder>('desc')
  const searchQuery = ref('')
  const selectedPaths = ref<Set<string>>(new Set())

  const groupMetaMap = computed<Record<string, StorageGroupSummary>>(() => {
    const map: Record<string, StorageGroupSummary> = {}
    for (const g of overview.value?.groups ?? []) {
      map[g.id] = g
    }
    return map
  })

  const displayedTotalBytes = computed<number>(() => {
    if (!overview.value) return 0
    return viewMode.value === 'all'
      ? overview.value.total_used_bytes
      : overview.value.cleanable_workspace_bytes ?? overview.value.workspace_used_bytes
  })

  const segments = computed<StorageSegmentItem[]>(() => {
    if (!overview.value) return []
    const cats = overview.value.categories
    const groupTotals: Record<string, number> = {}
    for (const g of overview.value.groups) {
      groupTotals[g.id] = 0
    }
    for (const cat of cats) {
      if (viewMode.value === 'workspace' && (!cat.cleanable || cat.is_reference_db)) continue
      groupTotals[cat.group_id] = (groupTotals[cat.group_id] ?? 0) + cat.size_bytes
    }

    const total = Object.values(groupTotals).reduce((acc, v) => acc + v, 0)
    if (total <= 0) return []

    return overview.value.groups
      .map((g) => {
        const sizeBytes = groupTotals[g.id] ?? 0
        return {
          id: g.id,
          name: g.name,
          color: g.color,
          sizeBytes,
          percent: Number(((sizeBytes / total) * 100).toFixed(2)),
        }
      })
      .filter((seg) => seg.sizeBytes > 0)
  })

  const cleanableCategories = computed<StorageCategorySummary[]>(() => {
    const list = (overview.value?.categories ?? []).filter((c) => c.cleanable)
    return [...list].sort((a, b) => b.size_bytes - a.size_bytes)
  })

  const protectedCategories = computed<StorageCategorySummary[]>(() => {
    const list = (overview.value?.categories ?? []).filter((c) => !c.cleanable)
    return [...list].sort((a, b) => b.size_bytes - a.size_bytes)
  })

  const cacheCategories = computed<StorageCategorySummary[]>(() =>
    cleanableCategories.value.filter((c) => c.cleanable_safe && c.size_bytes > 0)
  )

  const selectableItems = computed<StorageItemEntry[]>(() =>
    categoryItems.value.filter((item) => !item.locked)
  )

  const selectedCount = computed<number>(() => selectedPaths.value.size)

  const selectedBytes = computed<number>(() => {
    let sum = 0
    for (const item of categoryItems.value) {
      if (selectedPaths.value.has(item.rel_path)) {
        sum += item.size_bytes
      }
    }
    return sum
  })

  const allSelectableChecked = computed<boolean>(() => {
    if (selectableItems.value.length === 0) return false
    return selectableItems.value.every((item) => selectedPaths.value.has(item.rel_path))
  })

  async function loadOverview(): Promise<void> {
    loadingOverview.value = true
    try {
      const res = await getBridge().get_storage_overview()
      if (res && res.success) {
        overview.value = res
        statusAnnouncement.value = `${t('storage.used_label')}: ${formatBytes(displayedTotalBytes.value)}`
      }
    } catch (err) {
      log.error('扫描工作站存储占用失败:', err)
      appStore.showNotification('扫描存储空间失败，请检查后端服务状态', 'error')
    } finally {
      loadingOverview.value = false
    }
  }

  async function loadCategoryItems(categoryId: string): Promise<void> {
    loadingItems.value = true
    try {
      const minAgeDays = filterPreset.value === '7d' ? 7 : filterPreset.value === '30d' ? 30 : 0
      const minSizeMb = filterPreset.value === '100mb' ? 100 : 0
      const res = await getBridge().get_storage_category_items(categoryId, {
        sort_by: sortBy.value,
        order: sortOrder.value,
        min_age_days: minAgeDays,
        min_size_mb: minSizeMb,
        query: searchQuery.value,
      })
      if (res && res.success) {
        categoryItems.value = res.items
        categoryMeta.value = res.category
        // 清理已不存在或新近被锁定的选项
        const validSet = new Set(res.items.filter((i) => !i.locked).map((i) => i.rel_path))
        const nextSelected = new Set<string>()
        for (const p of selectedPaths.value) {
          if (validSet.has(p)) nextSelected.add(p)
        }
        selectedPaths.value = nextSelected
      }
    } catch (err) {
      log.error('加载存储分类明细失败:', err)
      appStore.showNotification('读取分类明细失败', 'error')
    } finally {
      loadingItems.value = false
    }
  }

  function openCategory(categoryId: string): void {
    activeCategoryId.value = categoryId
    filterPreset.value = 'all'
    sortBy.value = 'size'
    sortOrder.value = 'desc'
    searchQuery.value = ''
    selectedPaths.value = new Set()
    void loadCategoryItems(categoryId)
  }

  function closeCategory(): void {
    activeCategoryId.value = null
    categoryItems.value = []
    categoryMeta.value = null
    selectedPaths.value = new Set()
  }

  function applySortOption(value: string): void {
    const [field, order] = value.split(':')
    if (field === 'size' || field === 'mtime' || field === 'name') {
      sortBy.value = field
    }
    if (order === 'asc' || order === 'desc') {
      sortOrder.value = order
    }
    if (activeCategoryId.value) {
      void loadCategoryItems(activeCategoryId.value)
    }
  }

  function setFilterPreset(preset: StorageFilterPreset): void {
    filterPreset.value = preset
    if (activeCategoryId.value) {
      void loadCategoryItems(activeCategoryId.value)
    }
  }

  function triggerSearch(): void {
    if (activeCategoryId.value) {
      void loadCategoryItems(activeCategoryId.value)
    }
  }

  function toggleItemSelection(item: StorageItemEntry): void {
    if (item.locked) return
    const next = new Set(selectedPaths.value)
    if (next.has(item.rel_path)) {
      next.delete(item.rel_path)
    } else {
      next.add(item.rel_path)
    }
    selectedPaths.value = next
  }

  function toggleSelectAll(checked: boolean): void {
    if (!checked) {
      selectedPaths.value = new Set()
      return
    }
    const next = new Set<string>()
    for (const item of selectableItems.value) {
      next.add(item.rel_path)
    }
    selectedPaths.value = next
  }

  function notifyCleanOutcome(res: StorageCleanResult): void {
    const freedStr = formatBytes(res.freed_bytes || 0)
    const skippedCount = res.skipped_items?.length ?? 0
    const dbCount = (res.db_sync?.db_records_cleaned ?? 0) + (res.db_sync?.links_cleaned ?? 0)
    if (res.deleted_count === 0 && skippedCount === 0) {
      const msg = t('storage.clean_none')
      statusAnnouncement.value = msg
      appStore.showNotification(msg, 'info')
      return
    }
    if (skippedCount > 0) {
      const msg =
        dbCount > 0
          ? t('storage.clean_partial_with_db', {
              size: freedStr,
              count: res.deleted_count,
              dbCount,
              skipped: skippedCount,
            })
          : t('storage.clean_partial', {
              size: freedStr,
              count: res.deleted_count,
              skipped: skippedCount,
            })
      statusAnnouncement.value = msg
      appStore.showNotification(msg, 'warning')
      return
    }
    const msg =
      dbCount > 0
        ? t('storage.clean_success_with_db', {
            count: res.deleted_count,
            size: freedStr,
            dbCount,
          })
        : t('storage.clean_success', {
            count: res.deleted_count,
            size: freedStr,
          })
    statusAnnouncement.value = msg
    appStore.showNotification(msg, 'success')
  }

  async function handleCleanCache(): Promise<void> {
    if (!overview.value || overview.value.cleanable_cache_bytes <= 0 || isCleaning.value) return
    const sizeLabel = formatBytes(overview.value.cleanable_cache_bytes)
    const confirmed = await confirmDialog.confirm({
      title: t('storage.confirm_cache_title'),
      message: t('storage.confirm_cache_msg', { size: sizeLabel }),
      confirmText: t('storage.clean_cache_btn'),
      danger: false,
    })
    if (!confirmed) return

    isCleaning.value = true
    try {
      const res = await getBridge().clean_storage_cache()
      notifyCleanOutcome(res)
      await loadOverview()
    } catch (err) {
      log.error('清理缓存失败:', err)
      appStore.showNotification('清理缓存失败', 'error')
    } finally {
      isCleaning.value = false
    }
  }

  async function handleDeleteSelected(): Promise<void> {
    if (selectedPaths.value.size === 0 || isCleaning.value) return
    const paths = Array.from(selectedPaths.value)
    const estSize = formatBytes(selectedBytes.value)
    const confirmed = await confirmDialog.confirm({
      title: t('storage.confirm_delete_title'),
      message: t('storage.confirm_delete_msg', { count: paths.length, size: estSize }),
      confirmText: t('storage.delete_selected_btn', { count: paths.length }),
      danger: true,
    })
    if (!confirmed) return

    isCleaning.value = true
    try {
      const res = await getBridge().delete_storage_items(paths)
      notifyCleanOutcome(res)
      selectedPaths.value = new Set()
      if (activeCategoryId.value) {
        await Promise.all([loadCategoryItems(activeCategoryId.value), loadOverview()])
      } else {
        await loadOverview()
      }
    } catch (err) {
      log.error('批量删除存储条目失败:', err)
      appStore.showNotification('删除所选数据失败', 'error')
    } finally {
      isCleaning.value = false
    }
  }

  async function handleOpenDir(relPath: string): Promise<void> {
    try {
      await getBridge().open_storage_dir(relPath)
    } catch (err) {
      log.error('打开目录失败:', err)
      appStore.showNotification(t('storage.open_dir_error'), 'error')
    }
  }

  let unlistenEvent: (() => void) | null = null

  onMounted(() => {
    void loadOverview()
    unlistenEvent = onEvent((eventType, data) => {
      if (eventType === 'data_updated' && data && typeof data === 'object') {
        const mod = (data as { module?: unknown }).module
        if (mod === 'storage') {
          void loadOverview()
        }
      }
    })
  })

  onUnmounted(() => {
    if (unlistenEvent) {
      unlistenEvent()
      unlistenEvent = null
    }
  })

  return {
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
    cacheCategories,
    selectableItems,
    selectedCount,
    selectedBytes,
    allSelectableChecked,
    loadOverview,
    loadCategoryItems,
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
  }
}
