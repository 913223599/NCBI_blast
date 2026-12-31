<script setup lang="ts">
/**
 * SyntenyDotplotCanvas - 成对全基因组共线性点阵图 (Dotplot)
 * 正对角蓝线代表正向共线性，反对角红线代表倒位，离轴线段直观暴露易位与重复。
 */
import { computed, ref, watch } from 'vue'
import { BioAlertBanner } from '../../../../../components/ui'
import {
  calculateNiceTickStep,
  exportSvgElement,
  formatLength,
  formatTickLabel,
} from '../../../../../utils/genomeTrackKernel'
import type { SyntenyBlock, SyntenyGenomeTrack, SyntenyResult } from '../types'

const props = defineProps<{
  result: SyntenyResult
}>()

const svgRef = ref<SVGSVGElement | null>(null)
const genomeXId = ref<string>('')
const genomeYId = ref<string>('')

watch(
  () => props.result.genomes,
  (list) => {
    if (!list.length) return
    genomeXId.value = props.result.reference_genome_id || list[0]?.genome_id || ''
    const other = list.find((g) => g.genome_id !== genomeXId.value) || list[0]
    genomeYId.value = other?.genome_id || ''
  },
  { immediate: true }
)

const trackX = computed<SyntenyGenomeTrack | undefined>(() =>
  props.result.genomes.find((g) => g.genome_id === genomeXId.value)
)
const trackY = computed<SyntenyGenomeTrack | undefined>(() =>
  props.result.genomes.find((g) => g.genome_id === genomeYId.value)
)

const SIZE = 560
const PAD_L = 74
const PAD_R = 24
const PAD_T = 24
const PLOT = SIZE - PAD_L - PAD_R

const lenX = computed(() => Math.max(1, trackX.value?.total_length || 1))
const lenY = computed(() => Math.max(1, trackY.value?.total_length || 1))

const toX = (bp: number) => PAD_L + (bp / lenX.value) * PLOT
const toY = (bp: number) => PAD_T + PLOT - (bp / lenY.value) * PLOT

const ticksX = computed(() => {
  const step = calculateNiceTickStep(lenX.value, 6)
  const out: Array<{ pos: number; label: string }> = []
  for (let v = 0; v <= lenX.value; v += step) {
    out.push({ pos: toX(v), label: formatTickLabel(v, lenX.value) })
  }
  return out
})

const ticksY = computed(() => {
  const step = calculateNiceTickStep(lenY.value, 6)
  const out: Array<{ pos: number; label: string }> = []
  for (let v = 0; v <= lenY.value; v += step) {
    out.push({ pos: toY(v), label: formatTickLabel(v, lenY.value) })
  }
  return out
})

interface DotSegment {
  id: string
  x1: number
  y1: number
  x2: number
  y2: number
  color: string
  title: string
}

const segments = computed<DotSegment[]>(() => {
  const gx = genomeXId.value
  const gy = genomeYId.value
  if (!gx || !gy || gx === gy) return []

  const matchedBlocks: SyntenyBlock[] = (props.result.blocks || []).filter(
    (b) =>
      (b.target_genome_id === gx && b.query_genome_id === gy) ||
      (b.target_genome_id === gy && b.query_genome_id === gx)
  )

  return matchedBlocks.map((b) => {
    const xIsTarget = b.target_genome_id === gx
    const xs = xIsTarget ? b.t_start : b.q_start
    const xe = xIsTarget ? b.t_end : b.q_end
    const ys = xIsTarget ? b.q_start : b.t_start
    const ye = xIsTarget ? b.q_end : b.t_end

    const x1 = toX(xs)
    const x2 = toX(xe)
    const y1 = b.strand === '-' ? toY(ye) : toY(ys)
    const y2 = b.strand === '-' ? toY(ys) : toY(ye)
    const color =
      b.event_type === 'inversion'
        ? '#dc2626'
        : b.event_type === 'translocation'
          ? '#7c3aed'
          : '#2563eb'
    return {
      id: b.block_id,
      x1,
      y1,
      x2,
      y2,
      color,
      title: `${b.block_id} | ${b.event_type} | ${b.identity}% | ${formatLength(b.length_bp)} | X:${xs}..${xe}, Y:${ys}..${ye}`,
    }
  })
})

const currentPairMetric = computed(() => {
  const gx = genomeXId.value
  const gy = genomeYId.value
  if (!gx || !gy || gx === gy) return null
  return (
    (props.result.pair_metrics || []).find(
      (pm) =>
        (pm.genome_a === gx && pm.genome_b === gy) ||
        (pm.genome_a === gy && pm.genome_b === gx)
    ) || null
  )
})

const emptyStatusMessage = computed(() => {
  if (!genomeXId.value || !genomeYId.value) return ''
  if (genomeXId.value === genomeYId.value) {
    return '当前横轴与纵轴选择了同一条基因组，请切换为两条不同基因组以查看共线性点阵。'
  }
  if (currentPairMetric.value) {
    return `已完成「${trackX.value?.label || genomeXId.value}」与「${trackY.value?.label || genomeYId.value}」的直接比对，但在当前模式与阈值下未检出共线性区块（若为远缘/跨属噬菌体，可尝试切换蛋白同源 / 六框翻译或调低最小一致度）。`
  }
  return '当前选定两株之间未执行直接比对（初始范围可能为「相邻轨道成对」或「全部对参考基因组」），请切换已比对的基因组对查看，或在新建任务时选择「全两两比对」。'
})

function exportDotplot(fmt: 'svg' | 'png'): void {
  if (!svgRef.value) return
  exportSvgElement(
    svgRef.value,
    `dotplot_${trackX.value?.label || 'X'}_vs_${trackY.value?.label || 'Y'}.${fmt}`,
    fmt
  )
}
</script>

<template>
  <div class="dotplot-wrap">
    <div class="dot-toolbar">
      <div class="sel-pair">
        <label class="axis-field">
          <span>横轴 (X):</span>
          <select v-model="genomeXId" class="dot-select">
            <option v-for="g in result.genomes" :key="'x-' + g.genome_id" :value="g.genome_id">
              {{ g.label }} ({{ formatLength(g.total_length) }})
            </option>
          </select>
        </label>

        <label class="axis-field">
          <span>纵轴 (Y):</span>
          <select v-model="genomeYId" class="dot-select">
            <option v-for="g in result.genomes" :key="'y-' + g.genome_id" :value="g.genome_id">
              {{ g.label }} ({{ formatLength(g.total_length) }})
            </option>
          </select>
        </label>
      </div>

      <div class="dot-actions">
        <button type="button" class="dot-btn" @click="exportDotplot('svg')">导出 SVG</button>
        <button type="button" class="dot-btn" @click="exportDotplot('png')">导出 PNG</button>
      </div>
    </div>

    <div class="dot-body">
      <svg
        ref="svgRef"
        data-testid="synteny-dotplot-svg"
        class="dot-svg"
        :viewBox="`0 0 ${SIZE} ${SIZE}`"
        role="img"
        aria-label="成对全基因组共线性点阵图"
      >
        <rect :x="PAD_L" :y="PAD_T" :width="PLOT" :height="PLOT" fill="#ffffff" stroke="#334155" stroke-width="1.2" />

        <!-- Contig 分隔网格线 -->
        <line
          v-for="(ctg, idx) in (trackX?.contigs || []).slice(1)"
          :key="'gx-' + idx"
          :x1="toX(ctg.offset_start)"
          :y1="PAD_T"
          :x2="toX(ctg.offset_start)"
          :y2="PAD_T + PLOT"
          stroke="#e2e8f0"
          stroke-dasharray="3 3"
        />
        <line
          v-for="(ctg, idx) in (trackY?.contigs || []).slice(1)"
          :key="'gy-' + idx"
          :x1="PAD_L"
          :y1="toY(ctg.offset_start)"
          :x2="PAD_L + PLOT"
          :y2="toY(ctg.offset_start)"
          stroke="#e2e8f0"
          stroke-dasharray="3 3"
        />

        <!-- 坐标刻度 -->
        <g v-for="(tk, idx) in ticksX" :key="'tx-' + idx">
          <line :x1="tk.pos" :y1="PAD_T + PLOT" :x2="tk.pos" :y2="PAD_T + PLOT + 5" stroke="#475569" />
          <text :x="tk.pos" :y="PAD_T + PLOT + 17" text-anchor="middle" font-size="9.5" fill="#475569">{{ tk.label }}</text>
        </g>
        <g v-for="(tk, idx) in ticksY" :key="'ty-' + idx">
          <line :x1="PAD_L - 5" :y1="tk.pos" :x2="PAD_L" :y2="tk.pos" stroke="#475569" />
          <text :x="PAD_L - 8" :y="tk.pos + 3" text-anchor="end" font-size="9.5" fill="#475569">{{ tk.label }}</text>
        </g>

        <!-- 轴标题 -->
        <text :x="PAD_L + PLOT / 2" :y="SIZE - 12" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0f172a">
          {{ trackX?.label || '' }}
        </text>
        <text
          :x="16"
          :y="PAD_T + PLOT / 2"
          text-anchor="middle"
          font-size="11.5"
          font-weight="700"
          fill="#0f172a"
          :transform="`rotate(-90 16 ${PAD_T + PLOT / 2})`"
        >
          {{ trackY?.label || '' }}
        </text>

        <!-- 共线性对角线段 -->
        <line
          v-for="seg in segments"
          :key="seg.id"
          :x1="seg.x1"
          :y1="seg.y1"
          :x2="seg.x2"
          :y2="seg.y2"
          :stroke="seg.color"
          stroke-width="2.6"
          stroke-linecap="round"
        >
          <title>{{ seg.title }}</title>
        </line>
      </svg>

      <div class="dot-side-note">
        <h4>点阵图读图指南</h4>
        <p><strong>蓝线（正对角线）</strong>：两株基因组方向与相对位置保持一致的保守共线性区块。</p>
        <p><strong>红线（反对角线）</strong>：基因组内部发生反向倒位（Inversion）的区段。</p>
        <p><strong>紫线（离轴段）</strong>：相对主骨架发生位置易位（Translocation）的区段。</p>
        <p><strong>空白断口</strong>：对应单方特异插入岛、缺失区或尚未拼接闭合的 Contig 缺口。</p>
        <BioAlertBanner
          v-if="segments.length === 0"
          :tone="currentPairMetric ? 'info' : 'warning'"
          compact
          data-testid="dotplot-empty-notice"
          :message="emptyStatusMessage"
        />
        <p v-else class="stat-ok">当前成对共显示 {{ segments.length }} 条共线性区块线段。</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.dotplot-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.dot-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
}
.sel-pair {
  display: flex;
  align-items: center;
  gap: 8px 12px;
  font-size: 12px;
  color: var(--text-secondary);
  flex-wrap: wrap;
  flex: 1 1 360px;
  min-width: 0;
}
.axis-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}
.axis-field > span {
  flex-shrink: 0;
  font-weight: 600;
}
.dot-select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-card);
  color: var(--text-primary);
  font-size: 12px;
  min-width: 0;
  max-width: 280px;
  box-sizing: border-box;
}
.dot-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}
.dot-btn {
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  color: var(--text-primary);
  font-size: 11.5px;
  padding: 4px 10px;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.dot-body {
  display: grid;
  grid-template-columns: minmax(340px, 560px) minmax(220px, 1fr);
  gap: 16px;
  align-items: start;
}
@media (max-width: 960px) {
  .dot-body {
    grid-template-columns: 1fr;
  }
}
.dot-svg {
  width: 100%;
  max-width: 560px;
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
}
.dot-side-note {
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 14px;
  font-size: 12.5px;
  color: var(--text-secondary);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.dot-side-note h4 {
  margin: 0;
  font-size: 13.5px;
  color: var(--text-strong);
}
.dot-side-note p {
  margin: 0;
  line-height: 1.5;
}
.stat-ok {
  color: var(--status-completed-fg);
  font-weight: 600;
}
</style>
