<script setup lang="ts">
/**
 * NewPhageHostPredictor - 零点板新测序噬菌体宿主谱预测子面板
 * 支持任选一条已完成基因组注释或噬菌体结构分析任务，基于 RBP 尾丝蛋白 C 端同源比对与宿主防御对抗推算可裂解宿主，并一键导入实验设计。
 */
import { computed, ref, watch } from 'vue'
import { getBridge } from '../../../../../bridge'
import type {
  LinkableGenomicTask,
  PredictNewPhageResponse,
} from '../../../../../bridge/domains/biobankMatching'
import { createLogger } from '../../../../../utils/logger'
import type { ExperimentDesignSeed } from '../composables/useMatchingWorkspace'

const logger = createLogger('NewPhageHostPredictor')

export interface IncomingPredictTaskSeed {
  module: 'annotation' | 'phage_structure'
  taskId: string
  taskName?: string
  nonce: number
}

interface Props {
  panelId?: string | null
  hostSpecies?: string
  minLysisScore?: number
  minEop?: number
  availableTasks: LinkableGenomicTask[]
  incomingTask?: IncomingPredictTaskSeed | null
}

const props = withDefaults(defineProps<Props>(), {
  panelId: null,
  hostSpecies: '',
  minLysisScore: 2,
  minEop: 0.01,
  incomingTask: null,
})

const emit = defineEmits<{
  (e: 'send-to-design', seed: Omit<ExperimentDesignSeed, 'nonce'>): void
}>()

const selectedTaskKey = ref<string>('')
const minRbpPct = ref<number>(55)
const loading = ref<boolean>(false)
const errorText = ref<string>('')
const report = ref<PredictNewPhageResponse | null>(null)

const phageTasks = computed(() => {
  const base = props.availableTasks.filter(
    (t) =>
      t.module === 'phage_structure' ||
      (t.module === 'annotation' && (!t.sample_type || t.sample_type.toUpperCase() === 'PHAGE'))
  )
  const inc = props.incomingTask
  if (inc && !base.some((t) => t.module === inc.module && t.task_id === inc.taskId)) {
    return [
      {
        module: inc.module,
        task_id: inc.taskId,
        task_name: inc.taskName || inc.taskId,
        sample_type: 'PHAGE',
        updated_at: null,
        linked_sample_ids: [],
        summary: {},
      },
      ...base,
    ]
  }
  return base
})

watch(
  () => props.incomingTask?.nonce,
  () => {
    const inc = props.incomingTask
    if (!inc || !inc.taskId) return
    selectedTaskKey.value = `${inc.module}::${inc.taskId}`
    void runPrediction()
  },
  { immediate: true }
)

async function runPrediction(): Promise<void> {
  if (!selectedTaskKey.value) return
  const [mod, tid] = selectedTaskKey.value.split('::')
  if (!mod || !tid || (mod !== 'annotation' && mod !== 'phage_structure')) return

  const cleanPct = Number.isFinite(Number(minRbpPct.value))
    ? Math.max(30, Math.min(100, Math.round(Number(minRbpPct.value))))
    : 55
  minRbpPct.value = cleanPct

  loading.value = true
  errorText.value = ''
  try {
    const res = await getBridge().predictNewPhageHostRange({
      task_id: tid,
      task_module: mod,
      panel_id: props.panelId,
      host_species: props.hostSpecies?.trim() || undefined,
      min_lysis_score: props.minLysisScore,
      min_eop: props.minEop,
      min_rbp_similarity: Number((cleanPct / 100).toFixed(4)),
      limit: 60,
    })
    if (res && res.success !== false) {
      report.value = res
    } else {
      errorText.value = res?.error || '预测新噬菌体宿主谱失败'
    }
  } catch (err) {
    logger.error('新测序噬菌体宿主谱预测异常', err)
    errorText.value = '预测新噬菌体宿主谱时发生异常'
  } finally {
    loading.value = false
  }
}

function sendTopHostsToDesign(): void {
  const rep = report.value
  if (!rep || rep.predicted_hosts.length === 0) return
  const top = rep.predicted_hosts.slice(0, 24)
  emit('send-to-design', {
    hostIds: top.map((h) => h.host_strain_id || '').filter(Boolean),
    hostNames: top.map((h) => h.host_name),
    phageIds: rep.phage_sample_id ? [rep.phage_sample_id] : [],
    phageNames: rep.phage_sample_id ? [rep.query_name] : [],
    suggestedTitle: `新噬菌体 ${rep.query_name} 预测验证 (${top.length}株宿主)`,
  })
}
</script>

<template>
  <div class="new-phage-box" data-testid="new-phage-predictor">
    <div class="np-bar">
      <select
        v-model="selectedTaskKey"
        class="wb-select task-select"
        data-testid="new-phage-task-select"
      >
        <option value="">选择已完成注释或结构分析的噬菌体任务...</option>
        <option v-for="t in phageTasks" :key="`${t.module}::${t.task_id}`" :value="`${t.module}::${t.task_id}`">
          [{{ t.module === 'phage_structure' ? '结构' : '注释' }}] {{ t.task_name }}
        </option>
      </select>
      <label class="np-field">
        <span>尾丝相似 ≥</span>
        <input
          v-model.number="minRbpPct"
          type="number"
          min="30"
          max="100"
          step="5"
          class="wb-input num-xs"
        />
        <span>%</span>
      </label>
      <button
        type="button"
        class="wb-btn-primary compact-btn"
        :disabled="loading || !selectedTaskKey"
        data-testid="new-phage-predict-btn"
        @click="runPrediction"
      >
        {{ loading ? '比对预测中...' : '预测宿主谱' }}
      </button>
      <button
        v-if="report && report.predicted_hosts.length > 0"
        type="button"
        class="wb-btn-outline compact-btn"
        data-testid="new-phage-send-design-btn"
        @click="sendTopHostsToDesign"
      >
        导入前 {{ Math.min(24, report.predicted_hosts.length) }} 株宿主验证
      </button>
    </div>

    <div v-if="errorText" class="error-banner">{{ errorText }}</div>

    <template v-if="report">
      <div class="np-summary">
        <span>
          <strong>{{ report.query_name }}</strong>：识别到 <strong>{{ report.rbp_count }}</strong> 条尾丝/受体结合蛋白
          <template v-if="report.phage_lifestyle"> · 生活史：{{ report.phage_lifestyle }}</template>
          <template v-if="report.phage_anti_defenses.length">
            · 抗防御：{{ report.phage_anti_defenses.slice(0, 4).join('、') }}
          </template>
          <span class="muted-text">（引擎：{{ report.engine === 'blastp' ? '多核 BLASTP' : '离线序列比对' }}）</span>
        </span>
      </div>

      <div v-if="report.warnings.length" class="warn-banner">
        {{ report.warnings.join('；') }}
      </div>

      <div v-if="report.matched_reference_phages.length" class="ref-line">
        <span class="ref-label">最相似库内参考噬菌体：</span>
        <span
          v-for="ref in report.matched_reference_phages.slice(0, 6)"
          :key="ref.phage_sample_id"
          class="ref-chip"
        >
          <strong>{{ ref.phage_name }}</strong>
          <span>尾丝 {{ ref.rbp_similarity_pct }}%</span>
          <span v-if="ref.n_term_only" class="warn-tag">仅N端</span>
        </span>
      </div>

      <div v-if="report.predicted_hosts.length > 0" class="host-grid" data-testid="new-phage-hosts-list">
        <article v-for="h in report.predicted_hosts" :key="h.host_name" class="host-card">
          <div class="host-head">
            <strong>{{ h.host_name }}</strong>
            <span v-if="h.host_species" class="muted-text">{{ h.host_species }}</span>
            <span class="wb-chip mini-chip" :class="h.predicted_positive ? 'success' : 'info'">
              {{ Math.round(h.predicted_probability * 100) }}% · 预估 {{ h.estimated_lysis_score.toFixed(1) }} 分
            </span>
            <span v-if="h.genomic_evidence.countered_defenses.length" class="wb-chip success mini-chip">
              抵消 {{ h.genomic_evidence.countered_defenses.join('/') }}
            </span>
            <span v-if="h.genomic_evidence.uncountered_defenses.length" class="wb-chip danger mini-chip">
              未抵消防御 {{ h.genomic_evidence.uncountered_defenses.join('/') }}
            </span>
          </div>
          <div class="host-ev">{{ h.evidence.join('；') }}</div>
        </article>
      </div>
    </template>

    <div v-else class="empty-msg">
      选择一条已完成注释或结构分析的噬菌体任务，即可在未做湿实验点板前基于尾丝蛋白同源与宿主防御对抗预判可裂解宿主。
    </div>
  </div>
</template>

<style scoped>
.new-phage-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.np-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.task-select {
  min-width: 260px;
  max-width: 380px;
  padding: 5px 8px;
  font-size: 0.78rem;
}

.np-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 0.77rem;
  color: #475569;
}

.num-xs {
  width: 56px;
  padding: 4px 6px;
}

.compact-btn {
  padding: 5px 10px;
  font-size: 0.77rem;
}

.np-summary {
  padding: 7px 10px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 0.77rem;
  color: #334155;
}

.warn-banner {
  padding: 7px 10px;
  border-radius: 6px;
  background: #fef3c7;
  color: #92400e;
  font-size: 0.77rem;
}

.error-banner {
  padding: 7px 10px;
  border-radius: 6px;
  background: #fee2e2;
  color: #991b1b;
  font-size: 0.78rem;
}

.ref-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
}

.ref-label {
  color: #64748b;
}

.ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
}

.warn-tag {
  color: #b45309;
  font-weight: 600;
}

.host-grid {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.host-card {
  padding: 8px 10px;
  border: 1px solid #e2e8f0;
  border-radius: 7px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.host-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.8rem;
}

.host-ev {
  font-size: 0.74rem;
  color: #475569;
}

.mini-chip {
  font-size: 0.69rem;
}

.muted-text {
  color: #64748b;
  font-size: 0.74rem;
}

.empty-msg {
  padding: 18px;
  text-align: center;
  color: #64748b;
  font-size: 0.79rem;
}
</style>
