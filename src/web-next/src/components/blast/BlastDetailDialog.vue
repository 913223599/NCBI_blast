<script setup lang="ts">
/**
 * BlastDetailDialog - BLAST 全部比对明细弹窗（复用 BioDialog 原生 <dialog> 底座）
 */
import { BioDialog } from '../ui'

export interface BlastDetailHitItem {
  species?: string
  similarity: string
  evalue?: string | number
  acc?: string
  title?: string
}

defineProps<{
  show: boolean
  title: string
  data: BlastDetailHitItem[]
}>()

const emit = defineEmits<{
  (e: 'close'): void
}>()
</script>

<template>
  <BioDialog
    :open="show"
    :title="`${title} - 全部比对结果 (${data.length} 条)`"
    size="full"
    :body-padding="false"
    @close="emit('close')"
  >
    <table v-if="data.length > 0" class="detail-table">
      <thead>
        <tr>
          <th>#</th>
          <th>物种名称</th>
          <th>相似度</th>
          <th>E值</th>
          <th>Accession</th>
          <th>标题</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(hit, index) in data" :key="index" v-memo="[hit.acc, hit.similarity]">
          <td>{{ index + 1 }}</td>
          <td>{{ hit.species || '-' }}</td>
          <td>
            <span :class="parseFloat(hit.similarity) >= 98 ? 'high-id' : 'low-id'">
              {{ hit.similarity }}
            </span>
          </td>
          <td class="mono">{{ hit.evalue }}</td>
          <td class="mono">{{ hit.acc || '-' }}</td>
          <td class="title-cell">{{ hit.title || '-' }}</td>
        </tr>
      </tbody>
    </table>
    <div v-else class="loading-skeleton-container">
      <div v-for="i in 10" :key="i" class="skeleton-row"></div>
      <p class="loading-text">正在精准解析...</p>
    </div>

    <template #footer>
      <button type="button" class="wb-btn-primary" @click="emit('close')">确认</button>
    </template>
  </BioDialog>
</template>

<style scoped>
.detail-table { width: 100%; border-collapse: collapse; }
th { background: #f8fafc; padding: 12px 18px; font-size: 0.78rem; font-weight: 700; color: #475569; text-align: left; position: sticky; top: 0; z-index: 5; border-bottom: 1px solid #e2e8f0; }
td { padding: 12px 18px; border-bottom: 1px solid #f1f5f9; font-size: 0.85rem; }
.title-cell { color: #475569; max-width: 500px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
.high-id { color: #059669; font-weight: 700; }
.low-id { color: #ea580c; }
.loading-skeleton-container { padding: 20px; }
.skeleton-row { height: 12px; background: #f1f5f9; margin-bottom: 12px; border-radius: 4px; }
.loading-text { text-align: center; color: #94a3b8; font-size: 0.8rem; margin-top: 20px; }
</style>
