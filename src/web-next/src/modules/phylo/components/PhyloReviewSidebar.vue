<script setup lang="ts">
import { computed } from 'vue'
import { BioTabs, type BioTabItem } from '../../../components/ui'
import { usePhyloStore } from '../stores/usePhyloStore'
import DeliveryQcPanel from './DeliveryQcPanel.vue'
import PublicationExportPanel from './PublicationExportPanel.vue'
import VisualStylePanel from './VisualStylePanel.vue'

export type ReviewTabId = 'style' | 'export' | 'qc'

const props = defineProps<{
  activeTab: ReviewTabId
}>()

const emit = defineEmits<{
  (e: 'update:activeTab', tab: ReviewTabId): void
  (e: 'back-to-refs'): void
}>()

const store = usePhyloStore()

const showQcTab = computed(
  () => store.workbenchMode === 'phage_taxonomy' || Boolean(store.currentJob?.qc_report)
)

const qcStatusBadge = computed(() => {
  const st = store.currentJob?.qc_report?.overall_status
  if (st === 'pass') return { text: '通过', cls: 'b-pass' }
  if (st === 'warn') return { text: '警告', cls: 'b-warn' }
  if (st === 'fail') return { text: '未过', cls: 'b-fail' }
  return null
})

const reviewTabItems = computed<BioTabItem[]>(() => {
  const items: BioTabItem[] = [
    { value: 'style', label: '样式与布局', testId: 'review-tab-style' },
    {
      value: 'export',
      label: store.isPublicationStale ? '高清出图 *' : '高清出图',
      testId: 'review-tab-export',
    },
  ]
  if (showQcTab.value) {
    items.push({
      value: 'qc',
      label: qcStatusBadge.value ? `质检结论 (${qcStatusBadge.value.text})` : '质检结论',
      testId: 'review-tab-qc',
    })
  }
  return items
})

function onSelectReviewTab(val: string): void {
  if (val === 'style' || val === 'export' || val === 'qc') {
    emit('update:activeTab', val)
  }
}
</script>

<template>
  <aside class="review-sidebar">
    <div class="review-tabs">
      <BioTabs
        :model-value="props.activeTab"
        :items="reviewTabItems"
        variant="pill"
        size="sm"
        aria-label="右侧审查与出图页签"
        @update:model-value="onSelectReviewTab"
      />
    </div>

    <div class="review-body">
      <VisualStylePanel
        v-if="props.activeTab === 'style'"
        @go-export="emit('update:activeTab', 'export')"
      />
      <PublicationExportPanel v-else-if="props.activeTab === 'export'" />
      <DeliveryQcPanel
        v-else-if="props.activeTab === 'qc'"
        @back-to-refs="emit('back-to-refs')"
      />
    </div>
  </aside>
</template>

<style scoped>
.review-sidebar {
  width: 100%;
  height: 100%;
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #ffffff;
}

.review-tabs {
  display: flex;
  gap: 4px;
  padding: 8px 10px;
  border-bottom: 1px solid #e2e8f0;
  background: #f8fafc;
}

.tab-btn {
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 6px 6px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.tab-btn:hover {
  background: #eef2ff;
  color: #1e293b;
}

.tab-btn.active {
  background: #ffffff;
  border-color: #cbd5e1;
  color: #0f766e;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}

.dot-stale {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #2563eb;
}

.mini-badge {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 999px;
}
.b-pass { background: #dcfce7; color: #166534; }
.b-warn { background: #fef3c7; color: #92400e; }
.b-fail { background: #fee2e2; color: #991b1b; }

.review-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
}
</style>
