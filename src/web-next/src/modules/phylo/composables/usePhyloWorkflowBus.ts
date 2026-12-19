/**
 * usePhyloWorkflowBus.ts - 系统发育树工作台跨模块 workflowBus 消费与发送组合式函数
 */
import { computed, ref, watch } from 'vue'
import { useAppStore } from '../../../stores/app'
import { useWorkflowBusStore, type ArtifactInput } from '../../../stores/workflowBus'
import { recordSampleAnalysisLink } from '../../../utils/analysisLinkRecorder'
import { createLogger } from '../../../utils/logger'
import type { usePhyloStore } from '../stores/usePhyloStore'

const logger = createLogger('usePhyloWorkflowBus')

export function usePhyloWorkflowBus(
  store: ReturnType<typeof usePhyloStore>,
  goToStep: (step: 'input' | 'strategy' | 'execute' | 'review') => void
) {
  const appStore = useAppStore()
  const workflowBus = useWorkflowBusStore()
  const upstreamBusBanner = ref<string>('')
  const trackedStrainSampleIds = ref<string[]>([])

  async function consumeWorkflowPayload(): Promise<void> {
    const artifact = workflowBus.consume('phylo')
    if (!artifact) return
    try {
      const collectedIds = new Set<string>(trackedStrainSampleIds.value)
      if (artifact.sampleId && !artifact.sampleId.startsWith('ext:')) {
        collectedIds.add(artifact.sampleId)
      }
      for (const sid of artifact.sampleIds || []) {
        if (sid && !sid.startsWith('ext:') && !sid.startsWith('WF_') && !sid.startsWith('EXT_')) {
          collectedIds.add(sid)
        }
      }
      trackedStrainSampleIds.value = Array.from(collectedIds)

      if (artifact.newickText?.trim()) {
        store.loadNewickIntoViewer(artifact.newickText.trim(), null)
        goToStep('review')
        appStore.showNotification(`已接收上游 Newick 树: ${artifact.label}`, 'success')
        return
      }
      if (artifact.sequenceText?.trim()) {
        const fname = artifact.label
          ? `${artifact.label.replace(/[^a-zA-Z0-9._-]/g, '_')}.fasta`
          : 'upstream_sequences.fasta'
        await store.pasteSequences(artifact.sequenceText.trim(), fname)
        goToStep('strategy')
        return
      }
      const path = artifact.fastaPath || artifact.filePath || artifact.gbkPath
      if (path) {
        await store.importFiles([path])
        goToStep('strategy')
        return
      }
      if (artifact.sampleIds && artifact.sampleIds.length > 0) {
        upstreamBusBanner.value = `已接收上游样本集 (${artifact.sampleIds.length} 株): ${artifact.sampleIds.slice(0, 6).join(', ')}${artifact.sampleIds.length > 6 ? '...' : ''}`
        goToStep('input')
        appStore.showNotification(`已接收上游样本集 (${artifact.sampleIds.length} 株)`, 'info')
        return
      }
      if (artifact.matrixCsv?.trim()) {
        upstreamBusBanner.value = `已接收上游矩阵 (${artifact.label})，请确认样本或配置建树策略`
        goToStep('input')
        appStore.showNotification(`已接收上游矩阵: ${artifact.label}`, 'info')
      }
    } catch (err) {
      logger.warn('消费 workflowBus phylo 载荷失败:', err)
    }
  }

  function recordCompletedLinks(jobId: string): void {
    const job = store.currentJob
    if (!job || job.job_id !== jobId || trackedStrainSampleIds.value.length === 0) return
    for (const sid of trackedStrainSampleIds.value) {
      void recordSampleAnalysisLink({
        sampleId: sid,
        module: 'phylo',
        taskId: jobId,
        taskName: job.title || jobId,
        status: 'completed',
        resultPath: job.job_dir || '',
        metadata: {
          summary: {
            resolved_track: job.resolved_track,
            leaf_count: job.metrics?.leaf_count ?? null,
          },
        },
      })
    }
  }

  const sendToArtifact = computed<ArtifactInput>(() => ({
    kind: 'newick',
    label: store.currentJob?.title || 'Phylo_Tree.nwk',
    sourceModule: 'phylo',
    sourceTaskId: store.currentJob?.job_id,
    newickText: store.rawNewick || undefined,
    sampleIds: store.profile?.sample_ids,
    metadata: {
      workbenchMode: store.workbenchMode,
      journalTheme: store.visual.journalTheme,
    },
  }))

  watch(
    () => workflowBus.pendingByTarget.phylo,
    (pending) => {
      if (pending) {
        void consumeWorkflowPayload()
      }
    }
  )

  return {
    upstreamBusBanner,
    sendToArtifact,
    consumeWorkflowPayload,
    recordCompletedLinks,
  }
}
