<script setup lang="ts">
/**
 * GenomicFeatureBridgeBar - 侵染预测底部极简基因组特征状态条
 * 仅展示已关联任务与尾丝/防御特征就绪数；批量关联操作交由统一的 BatchLinkTasksModal 弹窗承接，
 * 日常单株关联可在样本详情弹窗或注释/结构分析结果页顶部直接完成。
 */
import { ref } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  GenomicFeatureStatusResponse,
  GenomicLinkCandidatesResponse,
} from '../../../../../bridge/domains/biobankMatching'
import BatchLinkTasksModal from '../../../../../components/strain/BatchLinkTasksModal.vue'
import { useAppStore } from '../../../../../stores/app'
import { createLogger } from '../../../../../utils/logger'

const logger = createLogger('GenomicFeatureBridgeBar')

interface Props {
  linkReport: GenomicLinkCandidatesResponse | null
  featureStatus: GenomicFeatureStatusResponse | null
  loadingLinks?: boolean
}

withDefaults(defineProps<Props>(), {
  loadingLinks: false,
})

const emit = defineEmits<{
  (e: 'refresh-all'): void
  (e: 'bridge-linked'): void
}>()

const appStore = useAppStore()
const showBatchModal = ref<boolean>(false)
const syncingFeatures = ref<boolean>(false)

async function handleSyncFeatures(): Promise<void> {
  syncingFeatures.value = true
  try {
    const res = await getBridge().syncGenomicFeatures({ force_refresh: false, prefer_blast: true })
    if (res && res.success !== false) {
      appStore.showNotification(
        `特征同步完成：尾丝噬菌体 ${res.phages_with_rbp} 株、防御宿主 ${res.hosts_with_defense} 株、比对缓存 ${res.homology_pairs_cached} 对`,
        'success'
      )
      emit('refresh-all')
      emit('bridge-linked')
    } else {
      appStore.showNotification(res?.error || '同步基因组特征失败', 'error')
    }
  } catch (err) {
    logger.error('同步尾丝与防御特征异常', err)
    appStore.showNotification('同步尾丝与防御特征时发生异常', 'error')
  } finally {
    syncingFeatures.value = false
  }
}

function handleModalLinked(): void {
  emit('refresh-all')
  emit('bridge-linked')
}
</script>

<template>
  <div class="status-strip" data-testid="bridge-sniffer-section">
    <span class="strip-summary">
      <strong>基因组特征就绪</strong>
      <template v-if="linkReport || featureStatus">
        · 已关联 {{ linkReport?.existing_links ?? 0 }} 条任务
        · 含尾丝噬菌体 <strong>{{ featureStatus?.phages_with_rbp ?? 0 }}</strong> 株
        · 含防御宿主 <strong>{{ featureStatus?.hosts_with_defense ?? 0 }}</strong> 株
        <span v-if="linkReport && linkReport.candidates.length > 0" class="wb-chip info mini-chip">
          可自动匹配 {{ linkReport.candidates.length }} 条
        </span>
      </template>
      <span class="strip-hint">（单株关联也可在注释/结构结果页或样本详情中直接绑定）</span>
    </span>
    <div class="strip-actions">
      <button
        type="button"
        class="inline-link-btn"
        data-testid="bridge-open-batch-btn"
        @click="showBatchModal = true"
      >
        批量关联任务
      </button>
      <button
        type="button"
        class="inline-link-btn"
        :disabled="syncingFeatures"
        data-testid="genomic-sync-btn"
        @click="handleSyncFeatures"
      >
        {{ syncingFeatures ? '提取中...' : '同步尾丝与防御特征' }}
      </button>
      <button
        type="button"
        class="inline-link-btn"
        :disabled="loadingLinks"
        data-testid="bridge-scan-btn"
        @click="emit('refresh-all')"
      >
        {{ loadingLinks ? '检查中...' : '刷新状态' }}
      </button>
    </div>

    <BatchLinkTasksModal
      v-if="showBatchModal"
      :open="showBatchModal"
      @close="showBatchModal = false"
      @linked="handleModalLinked"
    />
  </div>
</template>

<style scoped>
.status-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  font-size: 0.75rem;
  color: #334155;
}

.strip-summary {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.strip-hint {
  color: #64748b;
  font-size: 0.72rem;
}

.mini-chip {
  font-size: 0.69rem;
}

.strip-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.inline-link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
}

.inline-link-btn:hover {
  text-decoration: underline;
}

.inline-link-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
