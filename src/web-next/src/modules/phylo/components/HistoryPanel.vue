<script setup lang="ts">
/**
 * HistoryPanel (Phylo) - 系统发育分析历史列表（复用 WorkbenchHistoryList + WorkbenchHistoryCard）
 */
import { WorkbenchHistoryCard, WorkbenchHistoryList } from '../../../components/workbench'
import { usePhyloStore } from '../stores/usePhyloStore'
import type { PhyloJobRecord } from '../types/phylo'

const emit = defineEmits<{
  (e: 'opened-job'): void
}>()

const store = usePhyloStore()

function selectJob(job: PhyloJobRecord): void {
  if (job.newick) {
    store.loadNewickIntoViewer(job.newick, job)
    emit('opened-job')
  }
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    completed: '已完成',
    running: '运行中',
    pending: '排队中',
    cancelled: '已终止',
    failed: '失败',
  }
  return map[status] || status
}
</script>

<template>
  <WorkbenchHistoryList
    :count="store.historyJobs.length"
    :count-label="`分析历史记录 (${store.historyJobs.length})`"
    empty-title="暂无历史分析记录"
    @refresh="store.refreshHistory()"
  >
    <WorkbenchHistoryCard
      v-for="job in store.historyJobs"
      :key="job.job_id"
      :title="job.title"
      :status="job.status"
      :status-label="statusLabel(job.status)"
      :active="store.currentJob?.job_id === job.job_id"
      :progress="job.progress"
      :time-text="new Date(job.created_at * 1000).toLocaleString()"
      @select="selectJob(job)"
    >
      <template #badges>
        <span class="ph-tag">{{ job.resolved_track === 'genome' ? 'Mash 全基因组' : job.config.msa.toUpperCase() }}</span>
        <span class="ph-tag">{{ job.config.engine.toUpperCase() }} ({{ job.config.model }})</span>
        <span v-if="job.metrics" class="ph-tag">{{ job.metrics.leaf_count }} 叶</span>
        <span class="ph-tag">{{ job.elapsed_sec.toFixed(1) }}s</span>
      </template>

      <template #actions>
        <button
          v-if="job.status === 'pending' || job.status === 'running'"
          type="button"
          class="btn-mini danger"
          @click="store.cancelJobById(job.job_id)"
        >
          {{ job.status === 'pending' ? '取消排队' : '终止' }}
        </button>
        <button type="button" class="btn-mini" @click="store.applyConfigFromJob(job)">复用参数</button>
        <button type="button" class="btn-mini danger" @click="store.deleteHistoryJob(job.job_id)">删除</button>
      </template>
    </WorkbenchHistoryCard>
  </WorkbenchHistoryList>
</template>

<style scoped>
.ph-tag {
  font-size: 10px;
  font-weight: 600;
  color: var(--text-secondary);
  background: var(--bg-subtle);
  padding: 1px 5px;
  border-radius: var(--radius-xs);
  white-space: nowrap;
}
.btn-mini {
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  color: var(--text-primary);
  border-radius: var(--radius-xs);
  padding: 2px 7px;
  font-size: 10px;
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
}
.btn-mini.danger {
  color: var(--tone-error-fg);
  border-color: var(--tone-error-border);
}
</style>
