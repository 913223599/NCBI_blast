<script setup lang="ts">
/**
 * SyntenyBlocksTable - 共线性区块、结构变异与特异插入/缺失岛明细表
 * 遵循无障碍可排序表格规范：表头 <th scope="col"> 内置 <button type="button">，仅当前排序列设置 aria-sort。
 */
import { computed, ref } from 'vue'
import { formatLength } from '../../../../../utils/genomeTrackKernel'
import type { SyntenyBlock, SyntenyResult, SyntenyUnalignedIsland } from '../types'

const props = defineProps<{
  result: SyntenyResult
}>()

const emit = defineEmits<{
  (e: 'extract-region', payload: { genomeId: string; label: string; start: number; end: number; contigId?: string }): void
}>()

const subTab = ref<'blocks' | 'islands'>('blocks')
const eventFilter = ref<'all' | 'collinear' | 'inversion' | 'translocation'>('all')
const sortCol = ref<'length_bp' | 'identity' | 'event_type'>('length_bp')
const sortDir = ref<'ascending' | 'descending'>('descending')

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

function genomeLabel(gid: string): string {
  return props.result.genomes.find((g) => g.genome_id === gid)?.label || gid
}

function toggleSort(col: 'length_bp' | 'identity' | 'event_type'): void {
  if (sortCol.value === col) {
    sortDir.value = sortDir.value === 'ascending' ? 'descending' : 'ascending'
  } else {
    sortCol.value = col
    sortDir.value = col === 'event_type' ? 'ascending' : 'descending'
  }
}

const filteredBlocks = computed<SyntenyBlock[]>(() => {
  const list = (props.result.blocks || []).filter((b) =>
    eventFilter.value === 'all' ? true : b.event_type === eventFilter.value
  )
  const factor = sortDir.value === 'ascending' ? 1 : -1
  return [...list].sort((a, b) => {
    if (sortCol.value === 'event_type') {
      return factor * collator.compare(a.event_type, b.event_type)
    }
    return factor * (a[sortCol.value] - b[sortCol.value])
  })
})

const sortedIslands = computed<SyntenyUnalignedIsland[]>(() =>
  [...(props.result.islands || [])].sort((a, b) => b.length_bp - a.length_bp)
)

function eventBadgeText(ev: SyntenyBlock['event_type']): string {
  if (ev === 'inversion') return '倒位'
  if (ev === 'translocation') return '易位'
  return '正向共线性'
}
</script>

<template>
  <div class="tables-wrap">
    <div class="subtab-bar">
      <div class="subtabs" role="tablist" aria-label="明细表视图">
        <button
          type="button"
          role="tab"
          data-testid="synteny-subtab-blocks"
          class="subtab-btn"
          :aria-selected="subTab === 'blocks'"
          @click="subTab = 'blocks'"
        >
          共线性区块与结构变异 ({{ result.blocks.length }})
        </button>
        <button
          type="button"
          role="tab"
          data-testid="synteny-subtab-islands"
          class="subtab-btn"
          :aria-selected="subTab === 'islands'"
          @click="subTab = 'islands'"
        >
          特异插入 / 缺失岛 ({{ result.islands.length }})
        </button>
      </div>

      <div v-if="subTab === 'blocks'" class="filter-chips">
        <button type="button" class="f-chip" :class="{ active: eventFilter === 'all' }" @click="eventFilter = 'all'">全部</button>
        <button type="button" class="f-chip" :class="{ active: eventFilter === 'collinear' }" @click="eventFilter = 'collinear'">正向</button>
        <button type="button" class="f-chip" :class="{ active: eventFilter === 'inversion' }" @click="eventFilter = 'inversion'">倒位</button>
        <button type="button" class="f-chip" :class="{ active: eventFilter === 'translocation' }" @click="eventFilter = 'translocation'">易位</button>
      </div>
    </div>

    <!-- 共线性区块表 -->
    <div v-if="subTab === 'blocks'" class="table-scroll" role="region" aria-label="共线性区块表" tabindex="0">
      <table class="data-table">
        <thead>
          <tr>
            <th scope="col">区块 ID</th>
            <th scope="col">参考 / 目标区间</th>
            <th scope="col">查询区间</th>
            <th scope="col" :aria-sort="sortCol === 'event_type' ? sortDir : undefined">
              <button type="button" class="th-sort-btn" aria-description="Sortable" @click="toggleSort('event_type')">
                事件类型
              </button>
            </th>
            <th scope="col" :aria-sort="sortCol === 'length_bp' ? sortDir : undefined">
              <button type="button" class="th-sort-btn" aria-description="Sortable" @click="toggleSort('length_bp')">
                长度 (bp)
              </button>
            </th>
            <th scope="col" :aria-sort="sortCol === 'identity' ? sortDir : undefined">
              <button type="button" class="th-sort-btn" aria-description="Sortable" @click="toggleSort('identity')">
                一致度 (%)
              </button>
            </th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="blk in filteredBlocks" :key="blk.block_id">
            <td class="mono">{{ blk.block_id }}</td>
            <td>
              <strong>{{ genomeLabel(blk.target_genome_id) }}</strong>
              <div class="sub-coord">{{ blk.target_contig }}: {{ blk.t_start.toLocaleString() }}..{{ blk.t_end.toLocaleString() }}</div>
            </td>
            <td>
              <strong>{{ genomeLabel(blk.query_genome_id) }}</strong>
              <div class="sub-coord">{{ blk.query_contig }}: {{ blk.q_start.toLocaleString() }}..{{ blk.q_end.toLocaleString() }}</div>
            </td>
            <td>
              <span class="ev-pill" :class="blk.event_type">{{ eventBadgeText(blk.event_type) }} ({{ blk.strand }})</span>
            </td>
            <td class="mono">{{ formatLength(blk.length_bp) }}</td>
            <td class="mono">{{ blk.identity.toFixed(1) }}%</td>
            <td>
              <button
                type="button"
                class="row-act-btn"
                @click="
                  emit('extract-region', {
                    genomeId: blk.query_genome_id,
                    label: genomeLabel(blk.query_genome_id),
                    start: blk.q_start,
                    end: blk.q_end,
                  })
                "
              >
                发往 BLAST
              </button>
            </td>
          </tr>
          <tr v-if="filteredBlocks.length === 0">
            <td colspan="7" class="empty-cell">当前筛选条件下无共线性区块。</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 特异插入 / 缺失岛表 -->
    <div v-else class="table-scroll" role="region" aria-label="特异插入缺失岛表" tabindex="0">
      <table class="data-table">
        <thead>
          <tr>
            <th scope="col">岛 ID</th>
            <th scope="col">所属基因组与 Contig</th>
            <th scope="col">区间坐标 (bp)</th>
            <th scope="col">长度 / GC</th>
            <th scope="col">类型</th>
            <th scope="col">区间基因摘要</th>
            <th scope="col">联动鉴源</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="isl in sortedIslands" :key="isl.island_id">
            <td class="mono">{{ isl.island_id }}</td>
            <td>
              <strong>{{ genomeLabel(isl.genome_id) }}</strong>
              <div class="sub-coord">{{ isl.contig_id }}</div>
            </td>
            <td class="mono">{{ isl.start.toLocaleString() }}..{{ isl.end.toLocaleString() }}</td>
            <td class="mono">{{ formatLength(isl.length_bp) }} · GC {{ isl.gc_percent }}%</td>
            <td>
              <span class="ev-pill" :class="isl.island_kind === 'unique_insertion' ? 'island-ins' : 'island-del'">
                {{ isl.island_kind === 'unique_insertion' ? '查询独有插入' : '查询缺失区' }}
              </span>
            </td>
            <td class="prod-cell">
              <span v-if="isl.feature_products.length > 0">{{ isl.feature_products.slice(0, 3).join('; ') }}</span>
              <span v-else class="muted-txt">未注释区段（可发送 BLAST 鉴定来源）</span>
            </td>
            <td>
              <button
                type="button"
                data-testid="synteny-island-blast-btn"
                class="row-act-btn primary"
                @click="
                  emit('extract-region', {
                    genomeId: isl.genome_id,
                    label: genomeLabel(isl.genome_id),
                    start: isl.start,
                    end: isl.end,
                  })
                "
              >
                提取发往 BLAST
              </button>
            </td>
          </tr>
          <tr v-if="sortedIslands.length === 0">
            <td colspan="7" class="empty-cell">未检出超过阈值的特异插入或缺失岛。</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.tables-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.subtab-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.subtabs {
  display: flex;
  gap: 6px;
}
.subtab-btn {
  position: relative;
  border: none;
  background: transparent;
  padding: 6px 10px;
  font-size: 12.5px;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
}
.subtab-btn[aria-selected='true'] {
  color: #2563eb;
}
.subtab-btn[aria-selected='true']::after {
  content: '';
  position: absolute;
  inset: auto 4px 0;
  border-block-end: 2px solid #2563eb;
}
.filter-chips {
  display: flex;
  gap: 4px;
}
.f-chip {
  border: 1px solid #cbd5e1;
  background: #fff;
  color: #475569;
  font-size: 11.5px;
  padding: 3px 9px;
  border-radius: 5px;
  cursor: pointer;
}
.f-chip.active {
  background: #0f172a;
  color: #fff;
  border-color: #0f172a;
}
.table-scroll {
  overflow-x: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #fff;
}
.data-table {
  width: 100%;
  min-inline-size: 740px;
  border-collapse: collapse;
  font-size: 12px;
}
.data-table th {
  text-align: left;
  padding: 9px 10px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  color: #475569;
  font-weight: 700;
}
.data-table th:has(> button) {
  padding: 0;
}
.th-sort-btn {
  width: 100%;
  min-height: 32px;
  padding: 8px 10px;
  border: none;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.data-table th[aria-sort='ascending'] .th-sort-btn::after {
  content: ' ▲';
  font-size: 10px;
}
.data-table th[aria-sort='descending'] .th-sort-btn::after {
  content: ' ▼';
  font-size: 10px;
}
.data-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  color: #1e293b;
  vertical-align: middle;
}
.mono {
  font-family: Consolas, monospace;
}
.sub-coord {
  font-size: 11px;
  color: #64748b;
}
.ev-pill {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 4px;
  display: inline-block;
}
.ev-pill.collinear { background: #dbeafe; color: #1d4ed8; }
.ev-pill.inversion { background: #fee2e2; color: #b91c1c; }
.ev-pill.translocation { background: #ede9fe; color: #6d28d9; }
.ev-pill.island-ins { background: #fef3c7; color: #b45309; }
.ev-pill.island-del { background: #e0f2fe; color: #0369a1; }
.prod-cell {
  max-width: 240px;
}
.muted-txt {
  color: #94a3b8;
  font-size: 11.5px;
}
.row-act-btn {
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  color: #334155;
  font-size: 11px;
  padding: 3px 8px;
  border-radius: 5px;
  cursor: pointer;
}
.row-act-btn.primary {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 600;
}
.empty-cell {
  text-align: center;
  color: #94a3b8;
  padding: 24px;
}
</style>
