<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { getActivePinia } from 'pinia'
import TaskSampleLinkBadge from '../../../../../components/bio/TaskSampleLinkBadge.vue'
import SendToMenu from '../../../../../components/common/SendToMenu.vue'
import { useAppStore } from '../../../../../stores/app'
import type { SampleAnalysisLink } from '../../../../../stores/strain/types'
import type { ArtifactInput } from '../../../../../stores/workflowBus'
import { useI18n } from '../../../../../locales'
import type { ContigStructureResult, PhageStructureResult, StructureProteinItem, StructureTaskHistoryItem } from '../types'
import {
  buildModuleMatrixCards,
  formatCompletenessStatus,
  formatGenomeBp,
  formatTailLength,
  getMorphotypeTheme,
} from '../utils'
import StructuralOperonTrack from './StructuralOperonTrack.vue'
import TailMorphotypeDiagram from './TailMorphotypeDiagram.vue'
import TmpRulerChart from './TmpRulerChart.vue'
import type { Protein3DInitialContext } from './Protein3DViewerModal.vue'

type StructureTabId = 'overview' | 'operon' | 'tmp' | 'proteins'

interface EvidenceTierInfo {
  tier: 'Tier 1' | 'Tier 2' | 'Tier 3'
  cssClass: 'tier-1' | 'tier-2' | 'tier-3'
  label: string
  summary: string
}

const Protein3DViewerModal = defineAsyncComponent(() => import('./Protein3DViewerModal.vue'))

const props = defineProps<{
  task: StructureTaskHistoryItem
  result: PhageStructureResult | null
  isLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'download', fileType: 'json' | 'summary_tsv' | 'features_tsv' | 'tmp_tsv' | 'gbk'): void
  (e: 'open-folder'): void
  (e: 'open-viewer'): void
}>()

const appStore = useAppStore()
const { t } = useI18n()
const activeContigId = ref<string>('')
const activeTab = ref<StructureTabId>('overview')
const selectedLocusTag = ref<string>('')
const roleFilter = ref<'ALL' | 'STRUCTURAL'>('STRUCTURAL')
const searchText = ref<string>('')
const is3DViewerOpen = ref<boolean>(false)
const viewer3DContext = ref<Protein3DInitialContext | null>(null)

const STRUCTURE_TABS: Array<{ id: StructureTabId; label: string }> = [
  { id: 'overview', label: '总览与形态图' },
  { id: 'operon', label: '结构操纵子与模块' },
  { id: 'tmp', label: 'TMP 尾长标尺' },
  { id: 'proteins', label: '蛋白明细与 3D 联动' },
]

function handleSelectLocus(locusTag: string): void {
  selectedLocusTag.value = locusTag
}

function resolveDefaultResidueRange(item?: StructureProteinItem | null): string | undefined {
  if (!item || !item.length_aa || item.length_aa <= 0) return undefined
  return `1-${item.length_aa}`
}

function open3DViewerForProtein(item?: StructureProteinItem): void {
  const targetItem =
    item ||
    (selectedLocusTag.value
      ? activeContig.value?.structural_proteins.find((p) => p.locus_tag === selectedLocusTag.value)
      : undefined)
  if (targetItem?.locus_tag) {
    selectedLocusTag.value = targetItem.locus_tag
  }
  viewer3DContext.value = {
    taskId: props.result?.task_id || props.task?.task_id,
    locusTag: targetItem?.locus_tag,
    product: targetItem?.product || activeContig.value?.prediction?.morphotype_label_cn,
    lengthAa: targetItem?.length_aa,
    defaultResidueRange: resolveDefaultResidueRange(targetItem),
  }
  is3DViewerOpen.value = true
}

function buildProteinFasta(item: StructureProteinItem): string {
  const header = `>${item.locus_tag} ${item.role_label_cn || item.structural_role} | ${item.product || 'hypothetical protein'} | ${item.length_aa}aa`
  const seq = (item.translation || '').replace(/\s+/g, '')
  const lines: string[] = []
  for (let i = 0; i < seq.length; i += 80) {
    lines.push(seq.slice(i, i + 80))
  }
  return `${header}\n${lines.join('\n')}`
}

async function copyProteinFasta(item: StructureProteinItem): Promise<void> {
  if (!item.translation) {
    appStore.showNotification('该蛋白条目不含氨基酸序列', 'warning')
    return
  }
  try {
    await navigator.clipboard.writeText(buildProteinFasta(item))
    appStore.showNotification(`已复制 ${item.locus_tag} FASTA（可用于 AlphaFold / ESMFold 3D 建模）`, 'success')
  } catch {
    appStore.showNotification('剪贴板写入受限，请尝试导出 FAA 文件', 'warning')
  }
}

function exportStructuralProteinsFaa(): void {
  const items = filteredProteins.value.filter((p) => Boolean(p.translation))
  if (!items.length) {
    appStore.showNotification('当前筛选范围内无可导出的氨基酸序列', 'warning')
    return
  }
  const content = items.map(buildProteinFasta).join('\n') + '\n'
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  const safeName = (activeContig.value?.contig_id || props.result?.task_name || 'phage').replace(/[^a-zA-Z0-9._-]/g, '_')
  link.href = url
  link.download = `${safeName}_structural_proteins.faa`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
  appStore.showNotification(`已导出 ${items.length} 条结构蛋白 FAA，可用于 AlphaFold / Mol* 3D 结构分析`, 'success')
}

watch(
  () => props.result?.task_id,
  () => {
    const first = props.result?.contigs?.[0]
    activeContigId.value = first?.contig_id || ''
    selectedLocusTag.value = ''
    activeTab.value = 'overview'
  },
  { immediate: true }
)

watch(activeContigId, () => {
  selectedLocusTag.value = ''
})

function formatLifestyleHint(hint?: string): string {
  switch (hint) {
    case 'Lytic':
      return '专性烈性 (Lytic)'
    case 'Temperate':
      return '温和溶源 (Temperate)'
    case 'Uncertain':
      return '疑似温和/待核查 (Uncertain)'
    default:
      return '未知/序列不足 (Unknown)'
  }
}

const activeContig = computed<ContigStructureResult | null>(() => {
  const list = props.result?.contigs || []
  if (!list.length) return null
  return list.find((c) => c.contig_id === activeContigId.value) || list[0] || null
})

const theme = computed(() => getMorphotypeTheme(activeContig.value?.prediction.morphotype_code))
const moduleCards = computed(() =>
  activeContig.value ? buildModuleMatrixCards(activeContig.value.module_matrix) : []
)

const classScoreEntries = computed(() => {
  const scores = activeContig.value?.prediction.class_scores || {}
  const entries = Object.entries(scores).sort((a, b) => b[1] - a[1])
  const maxVal = Math.max(1, ...entries.map((e) => e[1]))
  return entries.map(([code, val]) => ({
    code,
    val,
    pct: Math.round((val / maxVal) * 100),
    theme: getMorphotypeTheme(code),
  }))
})

const aiProbEntries = computed(() => {
  const probs = activeContig.value?.ai_prediction?.calibrated_probs || {}
  return Object.entries(probs)
    .sort((a, b) => b[1] - a[1])
    .map(([code, prob]) => ({
      code,
      prob,
      pct: Math.round(prob * 1000) / 10,
      theme: getMorphotypeTheme(code),
    }))
})

const filteredProteins = computed(() => {
  const list = activeContig.value?.structural_proteins || []
  const kw = searchText.value.trim().toLowerCase()
  return list.filter((p) => {
    if (roleFilter.value === 'STRUCTURAL' && p.structural_role === 'OTHER' && !p.ptf_is_tail) return false
    if (!kw) return true
    return (
      p.locus_tag.toLowerCase().includes(kw) ||
      p.product.toLowerCase().includes(kw) ||
      (p.phrog_id || '').toLowerCase().includes(kw) ||
      (p.ptf_pfam || '').toLowerCase().includes(kw) ||
      (p.role_label_cn || '').toLowerCase().includes(kw)
    )
  })
})

const selectedProteinItem = computed<StructureProteinItem | null>(() => {
  if (!selectedLocusTag.value || !activeContig.value) return null
  return activeContig.value.structural_proteins.find((p) => p.locus_tag === selectedLocusTag.value) || null
})

const evidenceTier = computed<EvidenceTierInfo>(() => {
  const contig = activeContig.value
  if (!contig) {
    return {
      tier: 'Tier 3',
      cssClass: 'tier-3',
      label: '提示性推断',
      summary: '暂无 Contig 证据上下文，建议人工复核',
    }
  }
  const comp = contig.completeness
  const isHighComp =
    comp?.status === 'complete' ||
    comp?.status === 'high_quality' ||
    comp?.checkv_quality === 'Complete' ||
    comp?.checkv_quality === 'High-quality' ||
    (comp?.checkv_completeness != null && comp.checkv_completeness >= 85)

  const mm = contig.module_matrix
  const hasTailCore =
    mm.tail_sheath_count +
      mm.tail_tube_count +
      mm.major_tail_count +
      mm.tail_assembly_chaperone_count +
      mm.tape_measure_count +
      mm.tail_tubular_ab_count +
      mm.internal_virion_count +
      mm.tail_needle_count +
      mm.baseplate_count >
    0
  const modulePresenceFlags = [
    mm.head_packaging_count > 0,
    mm.connector_count > 0,
    hasTailCore,
    mm.tail_fiber_rbp_count > 0,
    mm.lysis_count + mm.integrase_count > 0,
    mm.non_tailed_marker_count > 0,
  ]
  const activeModules = modulePresenceFlags.filter(Boolean).length

  const ai = contig.ai_prediction
  const morphCode = contig.prediction.morphotype_code
  const aiTopProb = ai
    ? Math.max(ai.confidence || 0, ai.calibrated_probs?.[morphCode] ?? 0)
    : 0
  const aiStrongMatch = ai
    ? !ai.abstained && ai.agreement_with_rules && aiTopProb >= 0.75
    : contig.prediction.confidence >= 0.85

  const hasPtfOrPhold =
    (contig.ptf_tail_protein_count ?? 0) > 0 ||
    (contig.ptf_tail_clusters?.length ?? 0) > 0 ||
    (contig.phold_3d_rescued_orfs ?? 0) > 0 ||
    Boolean(contig.phold_3d_triggered) ||
    contig.structural_proteins.some(
      (p) => p.ptf_is_tail || (p.evidence_source || '').toLowerCase().includes('phold')
    )

  if (
    morphCode !== 'Incomplete' &&
    isHighComp &&
    aiStrongMatch &&
    activeModules >= 3 &&
    (hasPtfOrPhold || contig.tmp_analyses.length > 0 || activeModules >= 4)
  ) {
    return {
      tier: 'Tier 1',
      cssClass: 'tier-1',
      label: '高置信多维一致',
      summary: `完整度达标 · ${activeModules} 类结构模块互证${ai ? ` · AI 校准概率 ${(aiTopProb * 100).toFixed(0)}%` : ''}${hasPtfOrPhold ? ' · PTF/Phold 交叉印证' : ''}`,
    }
  }

  if (
    morphCode !== 'Incomplete' &&
    (activeModules >= 2 ||
      contig.tmp_analyses.length > 0 ||
      (contig.ptf_tail_protein_count ?? 0) > 0 ||
      contig.prediction.confidence >= 0.6)
  ) {
    return {
      tier: 'Tier 2',
      cssClass: 'tier-2',
      label: '中置信部分证据',
      summary: `已检出 ${activeModules} 类结构模块${contig.tmp_analyses.length > 0 ? ' + TMP 尾长支持' : ''}，建议结合人工审阅或补全注释`,
    }
  }

  return {
    tier: 'Tier 3',
    cssClass: 'tier-3',
    label: '提示性推断',
    summary: '完整性偏低或关键结构模块证据较弱，建议补测序列或启用 Phold 3D 复核',
  }
})

const hasActivePinia = Boolean(getActivePinia())
const linkedSampleId = ref<string>('')

function onSampleLinksChanged(links: SampleAnalysisLink[]): void {
  linkedSampleId.value = links[0]?.sample_id || ''
}

const sendToArtifact = computed<ArtifactInput>(() => {
  const res = props.result
  const contig = activeContig.value
  const gbkPath = res?.files?.gbk
  const sampleId =
    linkedSampleId.value ||
    (props.task as StructureTaskHistoryItem & { sample_id?: string }).sample_id ||
    undefined
  if (gbkPath) {
    return {
      kind: 'gbk',
      label: res?.task_name || contig?.contig_id || 'Phage_Structure.gbk',
      sourceModule: 'phage_structure',
      sourceTaskId: res?.task_id || props.task.task_id,
      sampleId,
      filePath: gbkPath,
      gbkPath,
      metadata: {
        morphotype: contig?.prediction.morphotype_code,
        evidenceTier: evidenceTier.value.tier,
      },
    }
  }
  const seqText = (contig?.structural_proteins || [])
    .filter((p) => Boolean(p.translation))
    .slice(0, 60)
    .map(buildProteinFasta)
    .join('\n')
  return {
    kind: 'fasta',
    label: res?.task_name || contig?.contig_id || 'Phage_Structure.faa',
    sourceModule: 'phage_structure',
    sourceTaskId: res?.task_id || props.task.task_id,
    sampleId,
    filePath: res?.files?.fasta || res?.files?.faa,
    fastaPath: res?.files?.fasta || res?.files?.faa,
    sequenceText: seqText || undefined,
    metadata: {
      morphotype: contig?.prediction.morphotype_code,
      evidenceTier: evidenceTier.value.tier,
    },
  }
})
</script>

<template>
  <div class="results-root">
    <div v-if="isLoading" class="loading-box">加载中...</div>

    <template v-else-if="result && activeContig">
      <!-- 1. 顶部操作工具栏 -->
      <div class="top-bar">
        <div class="tb-left">
          <h3>{{ result.task_name }}</h3>
          <span
            class="morph-badge"
            :style="{
              backgroundColor: theme.badgeBg,
              color: theme.badgeText,
              borderColor: theme.badgeBorder,
            }"
          >
            {{ activeContig.prediction.morphotype_label_cn }}
          </span>
          <span
            v-if="activeContig.phold_3d_triggered"
            class="time-chip phold-chip"
            :title="activeContig.phold_3d_trigger_reason || '已触发 Phold 3D 结构复核'"
          >
            3D 复核 +{{ activeContig.phold_3d_rescued_orfs ?? 0 }} ORF
          </span>
          <span
            v-if="activeContig.completeness?.checkv_quality"
            class="time-chip checkv-chip"
            data-testid="structure-checkv-badge"
          >
            CheckV {{ activeContig.completeness.checkv_quality }}<template v-if="activeContig.completeness.checkv_completeness != null"> ({{ activeContig.completeness.checkv_completeness }}%)</template><template v-if="activeContig.completeness.checkv_contamination != null && activeContig.completeness.checkv_contamination > 0"> · 污染 {{ activeContig.completeness.checkv_contamination }}%</template>
          </span>
          <span
            class="tier-badge"
            :class="evidenceTier.cssClass"
            :title="evidenceTier.summary"
            data-testid="structure-evidence-tier"
          >
            {{ evidenceTier.tier }} · {{ evidenceTier.label }}
          </span>
          <span class="time-chip">耗时 {{ result.elapsed_sec }} s</span>
          <TaskSampleLinkBadge
            v-if="hasActivePinia && (result.task_id || task.task_id)"
            module="phage_structure"
            :task-id="result.task_id || task.task_id"
            :task-name="result.task_name || task.task_name || task.task_id"
            sample-type-hint="PHAGE"
            :result-path="result.files?.json || result.files?.gbk || ''"
            :summary="(result.summary as Record<string, unknown> | undefined) || null"
            @links-changed="onSampleLinksChanged"
          />
        </div>

        <div class="tb-actions">
          <SendToMenu
            :artifact="sendToArtifact"
            :targets="['matching_predict', 'viewer', 'studio_genome_map', 'studio_synteny']"
            compact
          />
          <button
            v-if="result.files?.gbk"
            type="button"
            class="primary-btn"
            @click="emit('open-viewer')"
          >
            图谱查看
          </button>
          <button type="button" class="act-btn" @click="open3DViewerForProtein()">{{ t('structure3d.open_btn') }}</button>
          <button type="button" class="act-btn" @click="exportStructuralProteinsFaa">导出结构蛋白 FAA</button>
          <button type="button" class="act-btn" @click="emit('download', 'summary_tsv')">汇总 TSV</button>
          <button type="button" class="act-btn" @click="emit('download', 'features_tsv')">基因 TSV</button>
          <button type="button" class="act-btn" @click="emit('download', 'tmp_tsv')">TMP TSV</button>
          <button type="button" class="act-btn" @click="emit('download', 'json')">JSON</button>
          <button type="button" class="act-btn" @click="emit('open-folder')">打开目录</button>
        </div>
      </div>

      <!-- 多 Contig 选择条 -->
      <div v-if="result.contigs.length > 1" class="contig-switcher">
        <span class="cs-label">Contig ({{ result.contigs.length }}):</span>
        <button
          v-for="c in result.contigs"
          :key="c.contig_id"
          type="button"
          class="cs-btn"
          :class="{ active: c.contig_id === activeContig.contig_id }"
          @click="activeContigId = c.contig_id"
        >
          {{ c.contig_id }} ({{ getMorphotypeTheme(c.prediction.morphotype_code).shortLabel }})
        </button>
      </div>

      <!-- 1.5 四标签页导航与联动聚焦指示条 -->
      <div class="structure-tabs-bar">
        <div class="structure-tabs-list" role="tablist">
          <button
            v-for="tab in STRUCTURE_TABS"
            :key="tab.id"
            type="button"
            role="tab"
            :aria-selected="activeTab === tab.id"
            class="structure-tab-btn"
            :class="{ active: activeTab === tab.id }"
            :data-testid="`structure-tab-${tab.id}`"
            @click="activeTab = tab.id"
          >
            {{ tab.label }}
          </button>
        </div>

        <div v-if="selectedProteinItem" class="selected-locus-pill" data-testid="structure-selected-locus-pill">
          <span class="slp-tag">{{ selectedProteinItem.locus_tag }}</span>
          <span class="slp-role">{{ selectedProteinItem.role_label_cn || selectedProteinItem.structural_role }}</span>
          <button
            type="button"
            class="slp-btn"
            @click="activeTab = 'proteins'"
          >
            定位蛋白
          </button>
          <button
            type="button"
            class="slp-btn primary"
            @click="open3DViewerForProtein(selectedProteinItem)"
          >
            3D 视图
          </button>
          <button
            type="button"
            class="slp-clear"
            aria-label="清除聚焦"
            @click="selectedLocusTag = ''"
          >
            ×
          </button>
        </div>
      </div>

      <!-- Tab 1: 总览与形态图 -->
      <template v-if="activeTab === 'overview'">
        <!-- T3.2 证据等级摘要条 -->
        <div class="tier-banner" :class="evidenceTier.cssClass">
          <strong>{{ evidenceTier.tier }}（{{ evidenceTier.label }}）</strong>
          <span>{{ evidenceTier.summary }}</span>
        </div>

        <!-- 2. 核心 4 大 KPI 看板 -->
        <div class="kpi-grid">
          <div class="kpi-card highlight" :style="{ borderColor: theme.badgeBorder }">
            <div class="k-lbl">形态</div>
            <div class="k-val" :style="{ color: theme.accentColor }">
              {{ activeContig.prediction.morphotype_code }}
            </div>
            <div class="k-sub">{{ activeContig.prediction.tail_feature_tag }}</div>
          </div>
          <div class="kpi-card">
            <div class="k-lbl">置信度</div>
            <div class="k-val">{{ (activeContig.prediction.confidence * 100).toFixed(1) }}%</div>
            <div class="k-sub">生活史: {{ formatLifestyleHint(activeContig.prediction.lifestyle_hint) }}</div>
          </div>
          <div class="kpi-card">
            <div class="k-lbl">尾长</div>
            <div class="k-val">
              {{
                activeContig.prediction.estimated_tail_length_nm != null
                  ? `${activeContig.prediction.estimated_tail_length_nm} nm`
                  : activeContig.prediction.morphotype_code === 'Podoviridae-like'
                    ? '10–25 nm'
                    : activeContig.prediction.morphotype_code === 'Non-tailed'
                      ? '无尾'
                      : '未定标'
              }}
            </div>
            <div v-if="activeContig.prediction.morphotype_code !== 'Non-tailed'" class="k-sub">
              <template v-if="activeContig.prediction.morphotype_code === 'Podoviridae-like'">
                短尾，无 TMP
              </template>
              <template v-else>
                {{
                  formatTailLength(
                    activeContig.prediction.estimated_tail_length_nm,
                    activeContig.prediction.estimated_tail_range_nm
                  )
                }}
              </template>
            </div>
          </div>
          <div class="kpi-card">
            <div class="k-lbl">基因组</div>
            <div class="k-val">{{ formatGenomeBp(activeContig.length_bp) }}</div>
            <div class="k-sub">
              GC {{ activeContig.gc_percent }}% · 结构 {{ activeContig.hmm_matched_orfs }}/{{ activeContig.total_orfs }} ORF · Table {{ activeContig.genetic_code_used ?? 11 }}<template v-if="activeContig.completeness"> · {{ formatCompletenessStatus(activeContig.completeness.status) }}</template>
            </div>
          </div>
        </div>

        <!-- 3. 警告提示区 -->
        <div v-if="activeContig.prediction.warnings.length > 0" class="warn-box">
          <div v-for="(w, idx) in activeContig.prediction.warnings" :key="idx" class="warn-line">
            {{ w }}
          </div>
        </div>

        <!-- 4. 形态结构示意图（支持点击部位交叉联动） -->
        <TailMorphotypeDiagram
          :morphotype-code="activeContig.prediction.morphotype_code"
          :connector-profile="activeContig.connector_profile"
          :module-matrix="activeContig.module_matrix"
          :proteins="activeContig.structural_proteins"
          :estimated-length-nm="activeContig.prediction.estimated_tail_length_nm"
          :selected-locus-tag="selectedLocusTag"
          @select-locus="handleSelectLocus"
        />

        <!-- 5. 6大核心功能模块状态矩阵 + 形态得分竞争柱 -->
        <div class="split-row">
          <div class="panel-box">
            <h4>结构模块</h4>
            <div class="matrix-grid">
              <div
                v-for="m in moduleCards"
                :key="m.key"
                class="mat-item"
                :class="{ active: m.highlighted }"
              >
                <div class="mat-top">
                  <span class="mat-dot" :style="{ backgroundColor: m.highlighted ? m.color : '#cbd5e1' }"></span>
                  <span class="mat-title">{{ m.title }}</span>
                  <span class="mat-cnt">{{ m.count }}</span>
                </div>
                <div class="mat-sub">{{ m.detail }}</div>
              </div>
            </div>
          </div>

          <div class="panel-box">
            <h4>形态得分</h4>
            <div class="score-bars">
              <div v-for="sc in classScoreEntries" :key="sc.code" class="sc-row">
                <div class="sc-meta">
                  <span>{{ sc.theme.label }}</span>
                  <span class="sc-num">{{ sc.val }}</span>
                </div>
                <div class="sc-track">
                  <div
                    class="sc-fill"
                    :style="{ width: `${sc.pct}%`, backgroundColor: sc.theme.accentColor }"
                  ></div>
                </div>
              </div>
            </div>
            <div class="basis-box">
              <strong>依据：</strong>{{ activeContig.prediction.decision_basis }}
            </div>
          </div>
        </div>

        <!-- 5.5 AI 双轨校准概率与规则一致性卡片 -->
        <div v-if="activeContig.ai_prediction" class="panel-box ai-panel">
          <div class="ai-head">
            <div class="ai-title-wrap">
              <h4>AI 分类</h4>
              <span class="ai-ver-tag">{{ activeContig.ai_prediction.model_version }}</span>
            </div>
            <div class="ai-badges">
              <span
                class="ai-mode-pill"
                :class="activeContig.ai_prediction.mode === 'ai_deep_only' ? 'deep' : 'fusion'"
              >
                {{
                  activeContig.ai_prediction.mode === 'ai_deep_only'
                    ? '纯 AI（无 HMM）'
                    : '融合'
                }}
              </span>
              <span
                class="ai-agree-pill"
                :class="
                  activeContig.ai_prediction.abstained
                    ? 'abstained'
                    : activeContig.ai_prediction.agreement_with_rules
                      ? 'agree'
                      : 'conflict'
                "
              >
                {{
                  activeContig.ai_prediction.abstained
                    ? '拒识 (Incomplete)'
                    : activeContig.ai_prediction.agreement_with_rules
                      ? '与规则一致'
                      : '与规则不一致'
                }}
              </span>
            </div>
          </div>

          <div class="ai-body">
            <div class="score-bars">
              <div v-for="ap in aiProbEntries" :key="ap.code" class="sc-row">
                <div class="sc-meta">
                  <span>{{ ap.theme.label }}</span>
                  <span class="sc-num">{{ ap.pct.toFixed(1) }}%</span>
                </div>
                <div class="sc-track">
                  <div
                    class="sc-fill"
                    :style="{ width: `${ap.pct}%`, backgroundColor: ap.theme.accentColor }"
                  ></div>
                </div>
              </div>
            </div>

            <div class="ai-side-meta">
              <div class="ai-stat-row">
                <span>AI 判定：</span>
                <strong>
                  {{ getMorphotypeTheme(activeContig.ai_prediction.predicted_morphotype).shortLabel }}
                  ({{ (activeContig.ai_prediction.confidence * 100).toFixed(1) }}%)
                </strong>
              </div>
              <div class="ai-stat-row">
                <span>尾部蛋白最高置信度：</span>
                <span class="mono">{{ (activeContig.ai_prediction.deep_tail_prob_max * 100).toFixed(1) }}%</span>
              </div>
              <div class="ai-stat-row">
                <span>头部蛋白最高置信度：</span>
                <span class="mono">{{ (activeContig.ai_prediction.deep_head_prob_max * 100).toFixed(1) }}%</span>
              </div>
              <div v-if="activeContig.ai_prediction.entropy_norm !== undefined" class="ai-stat-row">
                <span>归一化熵：</span>
                <span class="mono">{{ Number(activeContig.ai_prediction.entropy_norm).toFixed(3) }}</span>
              </div>
              <div v-if="activeContig.ai_prediction.conflict_note" class="ai-conflict-note">
                {{ activeContig.ai_prediction.conflict_note }}
              </div>
            </div>
          </div>
        </div>

        <!-- 6. 证据链明细 -->
        <div class="panel-box">
          <h4>判定证据 ({{ activeContig.prediction.evidence_chain.length }})</h4>
          <div class="ev-list">
            <div v-for="(ev, idx) in activeContig.prediction.evidence_chain" :key="idx" class="ev-row">
              <span
                class="ev-target"
                :style="{
                  backgroundColor: getMorphotypeTheme(ev.target_morphotype).badgeBg,
                  color: getMorphotypeTheme(ev.target_morphotype).badgeText,
                }"
              >
                +{{ ev.weight }} &rarr; {{ getMorphotypeTheme(ev.target_morphotype).shortLabel }}
              </span>
              <span class="ev-detail">{{ ev.detail }}</span>
              <span v-if="ev.loci.length > 0" class="ev-loci">{{ ev.loci.join(', ') }}</span>
            </div>
          </div>
        </div>
      </template>

      <!-- Tab 2: 结构操纵子与模块 -->
      <template v-else-if="activeTab === 'operon'">
        <StructuralOperonTrack
          :proteins="activeContig.structural_proteins"
          :genome-length-bp="activeContig.length_bp"
          :selected-locus-tag="selectedLocusTag"
          @select-locus="handleSelectLocus"
        />

        <div class="panel-box">
          <h4>功能模块覆盖矩阵</h4>
          <div class="matrix-grid">
            <div
              v-for="m in moduleCards"
              :key="m.key"
              class="mat-item"
              :class="{ active: m.highlighted }"
            >
              <div class="mat-top">
                <span class="mat-dot" :style="{ backgroundColor: m.highlighted ? m.color : '#cbd5e1' }"></span>
                <span class="mat-title">{{ m.title }}</span>
                <span class="mat-cnt">{{ m.count }}</span>
              </div>
              <div class="mat-sub">{{ m.detail }}</div>
            </div>
          </div>
        </div>

        <div
          v-if="(activeContig.ptf_tail_protein_count ?? 0) > 0 || (activeContig.ptf_tail_clusters?.length ?? 0) > 0"
          class="panel-box"
        >
          <h4>
            PhageTailFinder 尾部簇
            <span class="ptf-head-tag">{{ activeContig.ptf_tail_protein_count ?? 0 }} 个尾部 ORF</span>
          </h4>
          <div v-if="(activeContig.ptf_tail_clusters?.length ?? 0) === 0" class="ptf-note">
            无连续尾部簇
          </div>
          <div v-else class="ptf-grid">
            <div v-for="cl in activeContig.ptf_tail_clusters || []" :key="cl.cluster_id" class="ptf-card">
              <div class="ptf-top">
                <strong>{{ cl.cluster_id }}</strong>
                <span class="ptf-prob">尾概率 {{ (cl.mean_tail_prob * 100).toFixed(1) }}%</span>
              </div>
              <div class="ptf-coord">{{ cl.start_bp }}..{{ cl.end_bp }} bp · {{ cl.orf_count }} ORF · 新颖 {{ cl.novel_orf_count }}</div>
              <div class="ptf-loci">{{ cl.loci.slice(0, 8).join(', ') }}{{ cl.loci.length > 8 ? ` (+${cl.loci.length - 8})` : '' }}</div>
            </div>
          </div>
        </div>
      </template>

      <!-- Tab 3: TMP 尾长标尺 -->
      <template v-else-if="activeTab === 'tmp'">
        <TmpRulerChart
          :tmp-list="activeContig.tmp_analyses"
          :selected-locus-tag="selectedLocusTag"
          @select-locus="handleSelectLocus"
        />
      </template>

      <!-- Tab 4: 蛋白明细与 3D 联动 -->
      <template v-else>
        <div class="panel-box">
          <div class="tbl-head">
            <h4>结构蛋白 ({{ filteredProteins.length }})</h4>
            <div class="tbl-controls">
              <select v-model="roleFilter" class="filter-sel">
                <option value="STRUCTURAL">仅结构/尾部 ORF</option>
                <option value="ALL">全部 ORF</option>
              </select>
              <input v-model="searchText" type="text" class="search-inp" placeholder="搜索基因 / PHROG / 产物" />
            </div>
          </div>
          <div class="tbl-wrap">
            <table class="feat-table">
              <thead>
                <tr>
                  <th>Locus Tag</th>
                  <th>区间 (bp)</th>
                  <th>长度 (aa)</th>
                  <th>结构角色</th>
                  <th>PHROG ID</th>
                  <th>HMM Score</th>
                  <th>PhageTailFinder</th>
                  <th>注释</th>
                  <th>来源</th>
                  <th>3D 建模序列</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="p in filteredProteins"
                  :key="p.locus_tag"
                  :class="{ 'is-selected-row': selectedLocusTag === p.locus_tag }"
                  :data-locus="p.locus_tag"
                  :data-selected="selectedLocusTag === p.locus_tag ? 'true' : undefined"
                  @click="handleSelectLocus(p.locus_tag)"
                >
                  <td class="mono bold">{{ p.locus_tag }}</td>
                  <td class="mono">{{ p.start }}..{{ p.end }} ({{ p.strand }})</td>
                  <td class="mono">{{ p.length_aa }}</td>
                  <td><span class="role-badge">{{ p.role_label_cn || p.structural_role }}</span></td>
                  <td class="mono">{{ p.phrog_id || '-' }}</td>
                  <td class="mono">{{ p.hmm_score > 0 ? p.hmm_score : '-' }}</td>
                  <td class="mono">
                    <span v-if="p.ptf_is_tail" class="ptf-pill">
                      TAIL {{ ((p.ptf_tail_prob ?? 0) * 100).toFixed(0) }}%{{ p.ptf_pfam ? ` (${p.ptf_pfam})` : '' }}
                    </span>
                    <span v-else-if="p.ptf_pfam" class="ptf-muted">{{ p.ptf_pfam }}</span>
                    <span v-else>-</span>
                  </td>
                  <td>{{ p.product }}</td>
                  <td class="mono">{{ p.evidence_source }}</td>
                  <td>
                    <div class="row-3d-actions">
                      <button
                        type="button"
                        class="act-btn"
                        :disabled="!p.translation"
                        title="复制氨基酸 FASTA 用于 AlphaFold / ESMFold / Mol* 3D 结构分析"
                        @click.stop="copyProteinFasta(p)"
                      >
                        复制 FASTA
                      </button>
                      <button
                        type="button"
                        class="act-btn"
                        :data-testid="`open-3d-${p.locus_tag}`"
                        title="在交互式 3D 结构检视窗查看蛋白结构或加载 PDB/AlphaFold"
                        @click.stop="open3DViewerForProtein(p)"
                      >
                        {{ t('structure3d.row_btn') }}
                      </button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </template>

    <Protein3DViewerModal
      v-if="is3DViewerOpen"
      v-model:open="is3DViewerOpen"
      :context="viewer3DContext"
    />
  </div>
</template>

<style scoped src="./structureResults.css"></style>
<style scoped>
.tier-badge {
  font-size: 0.74rem;
  font-weight: 700;
  padding: 3px 9px;
  border-radius: 999px;
  border: 1px solid transparent;
}

.tier-badge.tier-1,
.tier-banner.tier-1 {
  background: #ecfdf5;
  color: #047857;
  border-color: #a7f3d0;
}

.tier-badge.tier-2,
.tier-banner.tier-2 {
  background: #fffbeb;
  color: #b45309;
  border-color: #fde68a;
}

.tier-badge.tier-3,
.tier-banner.tier-3 {
  background: #f8fafc;
  color: #475569;
  border-color: #cbd5e1;
}

.tier-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 7px 12px;
  border-radius: 9px;
  border: 1px solid;
  font-size: 0.8rem;
}

.structure-tabs-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 6px 10px;
}

.structure-tabs-list {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.structure-tab-btn {
  padding: 5px 12px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: #475569;
  font-size: 0.81rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.structure-tab-btn:hover {
  background: #f1f5f9;
  color: #0f172a;
}

.structure-tab-btn.active {
  background: #eff6ff;
  color: #1d4ed8;
  border-color: #bfdbfe;
}

.selected-locus-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 8px;
  border-radius: 999px;
  background: #eff6ff;
  border: 1px solid #93c5fd;
  font-size: 0.75rem;
}

.slp-tag {
  font-family: ui-monospace, monospace;
  font-weight: 700;
  color: #1d4ed8;
}

.slp-role {
  color: #334155;
}

.slp-btn {
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #1e293b;
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 0.72rem;
  font-weight: 600;
  cursor: pointer;
}

.slp-btn.primary {
  background: #2563eb;
  border-color: #2563eb;
  color: #ffffff;
}

.slp-clear {
  border: none;
  background: transparent;
  color: #64748b;
  font-size: 0.9rem;
  font-weight: 700;
  cursor: pointer;
  padding: 0 3px;
}

.feat-table tbody tr {
  cursor: pointer;
}

.feat-table tbody tr:hover {
  background: #f8fafc;
}

.feat-table tbody tr.is-selected-row {
  background: #eff6ff;
  outline: 1px solid #93c5fd;
}
</style>
