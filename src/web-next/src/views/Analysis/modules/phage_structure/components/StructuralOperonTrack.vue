<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { StructureProteinItem } from '../types'
import { getRoleTrackColor } from '../utils'
import { buildLinearArrowPath, createLinearScale, formatBpAxis } from '../../../../../utils/genomeTrackKernel'

const props = defineProps<{
  proteins: StructureProteinItem[]
  genomeLengthBp: number
  selectedLocusTag?: string
}>()

const emit = defineEmits<{
  (e: 'select-locus', locusTag: string): void
}>()

const onlyStructural = ref<boolean>(true)
const hoveredProtein = ref<StructureProteinItem | null>(null)
const localSelectedTag = ref<string>('')

const effectiveSelectedTag = computed(() => props.selectedLocusTag ?? localSelectedTag.value)

const activeSelectedProtein = computed<StructureProteinItem | null>(() => {
  const tag = effectiveSelectedTag.value
  if (!tag) return null
  return props.proteins.find((p) => p.locus_tag === tag) || null
})

const bannerProtein = computed<StructureProteinItem | null>(
  () => hoveredProtein.value || activeSelectedProtein.value
)

watch(
  () => props.selectedLocusTag,
  (tag) => {
    if (tag) {
      localSelectedTag.value = tag
    }
  },
  { immediate: true }
)

function handleSelectGene(p: StructureProteinItem): void {
  localSelectedTag.value = p.locus_tag
  hoveredProtein.value = p
  emit('select-locus', p.locus_tag)
}

const visibleProteins = computed(() => {
  if (!onlyStructural.value) return props.proteins
  return props.proteins.filter(
    (p) => p.structural_role !== 'OTHER' || p.ptf_is_tail || p.locus_tag === effectiveSelectedTag.value
  )
})

const safeTotalBp = computed(() => Math.max(1000, props.genomeLengthBp || 1))
const svgW = 820
const padL = 24
const padR = 24
const spanW = svgW - padL - padR
const linearScale = computed(() => createLinearScale(0, safeTotalBp.value, padL, spanW))

function buildArrowPath(p: StructureProteinItem): string {
  const clampedStart = Math.max(0, Math.min(p.start, safeTotalBp.value))
  const clampedEnd = Math.max(0, Math.min(p.end, safeTotalBp.value))
  const x1 = linearScale.value.toX(clampedStart)
  const x2 = Math.max(x1 + 4, linearScale.value.toX(clampedEnd))
  const yMid = p.strand === '+' ? 42 : 76
  const h = 11
  return buildLinearArrowPath({
    x1,
    x2,
    yTop: yMid - h,
    yBot: yMid + h,
    strand: p.strand,
    minWidthForArrow: 4,
    maxArrowWidth: 8,
    arrowRatio: 0.4,
  })
}
</script>

<template>
  <div class="operon-card">
    <div class="operon-head">
      <h4>基因轨道 ({{ formatBpAxis(safeTotalBp) }})</h4>
      <label class="toggle-lbl">
        <input v-model="onlyStructural" type="checkbox" />
        <span>
          仅结构 ORF ({{ proteins.filter((p) => p.structural_role !== 'OTHER' || p.ptf_is_tail).length }}/{{ proteins.length }})
        </span>
      </label>
    </div>

    <div class="legend-row">
      <span class="lg-item"><i style="background:#0ea5e9"></i>头部/包装</span>
      <span class="lg-item"><i style="background:#8b5cf6"></i>连接器</span>
      <span class="lg-item"><i style="background:#1d4ed8"></i>尾鞘 TSP</span>
      <span class="lg-item"><i style="background:#16a34a"></i>MTP/TTP/TAP</span>
      <span class="lg-item"><i style="background:#f59e0b"></i>TMP 卷尺</span>
      <span class="lg-item"><i style="background:#ea580c"></i>短尾注入模块</span>
      <span class="lg-item"><i style="background:#0d9488"></i>尾丝 RBP</span>
      <span class="lg-item"><i style="background:#e11d48"></i>裂解/整合</span>
    </div>

    <div class="track-wrap" @mouseleave="hoveredProtein = null">
      <svg :viewBox="`0 0 ${svgW} 112`" class="track-svg">
        <line :x1="padL" y1="59" :x2="svgW - padR" y2="59" stroke="#cbd5e1" stroke-width="1.5" />
        <path
          v-for="p in visibleProteins"
          :key="p.locus_tag"
          :d="buildArrowPath(p)"
          :fill="getRoleTrackColor(p.structural_role)"
          :stroke="effectiveSelectedTag === p.locus_tag ? '#0f172a' : '#ffffff'"
          :stroke-width="effectiveSelectedTag === p.locus_tag ? 2.2 : 0.6"
          :data-locus="p.locus_tag"
          :class="['gene-poly', { 'is-selected': effectiveSelectedTag === p.locus_tag }]"
          @click="handleSelectGene(p)"
          @mouseenter="hoveredProtein = p"
        />
      </svg>
    </div>

    <div v-if="bannerProtein" class="selected-banner" data-testid="operon-selected-banner">
      <span class="sb-locus">{{ bannerProtein.locus_tag }}</span>
      <span class="sb-role">{{ bannerProtein.role_label_cn || bannerProtein.structural_role }}</span>
      <span class="sb-coord">{{ bannerProtein.start }}..{{ bannerProtein.end }} bp ({{ bannerProtein.strand }}) · {{ bannerProtein.length_aa }} aa</span>
      <span v-if="bannerProtein.phrog_id" class="sb-phrog">{{ bannerProtein.phrog_id }} (score {{ bannerProtein.hmm_score }})</span>
      <span v-if="bannerProtein.ptf_is_tail" class="sb-phrog">
        PTF 尾概率 {{ (bannerProtein.ptf_tail_prob * 100).toFixed(0) }}%
        {{ bannerProtein.ptf_pfam ? `(${bannerProtein.ptf_pfam})` : '' }}
      </span>
      <span class="sb-prod">{{ bannerProtein.product }}</span>
    </div>
  </div>
</template>

<style scoped>
.operon-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 10px 14px;
}

.operon-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}

h4 {
  margin: 0;
  font-size: 0.9rem;
  color: #0f172a;
}

.toggle-lbl {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.82rem;
  color: #334155;
  cursor: pointer;
}

.legend-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 0.72rem;
  color: #475569;
}

.lg-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.lg-item i {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 3px;
}

.track-wrap {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 4px;
}

.track-svg {
  width: 100%;
  height: auto;
  display: block;
}

.gene-poly {
  cursor: pointer;
  transition: opacity 0.12s;
}

.gene-poly:hover {
  opacity: 0.82;
}

.selected-banner {
  margin-top: 6px;
  padding: 5px 9px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  font-size: 0.8rem;
}

.sb-locus {
  font-weight: 700;
  font-family: ui-monospace, monospace;
  color: #1d4ed8;
}

.sb-role {
  background: #ffffff;
  border: 1px solid #93c5fd;
  color: #1e40af;
  padding: 1px 7px;
  border-radius: 999px;
  font-weight: 600;
}

.sb-coord,
.sb-phrog {
  color: #475569;
  font-family: ui-monospace, monospace;
}

.sb-prod {
  color: #0f172a;
  font-weight: 500;
}
</style>
