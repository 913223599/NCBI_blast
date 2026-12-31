<script setup lang="ts">
/**
 * SyntenyOverviewMatrix - 成对 ANI / 共线性覆盖度总览与拼接 Contig 重排定向诊断表
 */
import { formatLength } from '../../../../../utils/genomeTrackKernel'
import type { SyntenyResult } from '../types'

const props = defineProps<{
  result: SyntenyResult
}>()

const emit = defineEmits<{
  (e: 'download-reordered', genomeId: string, label: string): void
}>()

function genomeLabel(gid: string): string {
  return props.result.genomes.find((g) => g.genome_id === gid)?.label || gid
}
</script>

<template>
  <div class="overview-wrap">
    <section class="ov-card">
      <h4>成对基因组共线性与 ANI 统计汇总</h4>
      <div class="table-scroll" role="region" aria-label="成对共线性指标表" tabindex="0">
        <table class="ov-table">
          <thead>
            <tr>
              <th scope="col">参考 / 基因组 A</th>
              <th scope="col">查询 / 基因组 B</th>
              <th scope="col">区块数 (正/倒/易)</th>
              <th scope="col">共线性覆盖率 (A / B)</th>
              <th scope="col">倒位占比</th>
              <th scope="col">平均一致度</th>
              <th scope="col">OrthoANI / AF</th>
              <th scope="col">分类判定</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(pm, idx) in result.pair_metrics" :key="'pm-' + idx">
              <td>
                <strong>{{ genomeLabel(pm.genome_a) }}</strong>
              </td>
              <td>
                <strong>{{ genomeLabel(pm.genome_b) }}</strong>
                <span class="pair-kind-tag" :class="{ cross: !pm.is_adjacent }">
                  {{ pm.is_adjacent ? '相邻' : '跨轨' }}
                </span>
              </td>
              <td class="mono">{{ pm.block_count }} ({{ pm.collinear_count }}/{{ pm.inversion_count }}/{{ pm.translocation_count }})</td>
              <td class="mono">{{ pm.coverage_a_pct }}% / {{ pm.coverage_b_pct }}%</td>
              <td class="mono">{{ pm.inversion_pct }}%</td>
              <td class="mono">{{ pm.mean_identity }}%</td>
              <td class="mono">
                {{ pm.ani !== null && pm.ani !== undefined ? `${pm.ani}%` : '-' }}
                / {{ pm.af !== null && pm.af !== undefined ? `${pm.af}%` : '-' }}
              </td>
              <td>{{ pm.taxonomy_call || '-' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="ov-card">
      <h4>各拼接基因组 Contig 重排定向与下载</h4>
      <div class="genome-diag-grid">
        <div v-for="g in result.genomes" :key="g.genome_id" class="diag-box">
          <div class="diag-head">
            <div>
              <strong>{{ g.label }}</strong>
              <span v-if="g.is_reference" class="ref-tag">参考基因组</span>
              <div class="diag-meta">
                总长 {{ formatLength(g.total_length) }} · {{ g.contig_count }} Contigs · N50 {{ formatLength(g.n50) }} · GC {{ g.gc_percent }}%
              </div>
            </div>
            <button
              v-if="g.source_path"
              type="button"
              class="dl-reord-btn"
              @click="emit('download-reordered', g.genome_id, g.label)"
            >
              下载重排 FASTA
            </button>
          </div>

          <div class="contig-chips">
            <span
              v-for="c in g.contigs.slice(0, 24)"
              :key="c.contig_id"
              class="c-chip"
              :class="{ flipped: c.flipped, unplaced: c.unplaced }"
              :title="`顺序 #${c.display_order + 1} | 原始 #${c.original_index + 1} | ${formatLength(c.length)} | 方向 ${c.orientation}`"
            >
              #{{ c.display_order + 1 }} {{ c.contig_id }} ({{ formatLength(c.length) }})
              <b v-if="c.flipped"> [翻]</b>
              <b v-if="c.unplaced"> [未定位]</b>
              <b v-if="c.circular_shift_bp > 0"> [旋{{ formatLength(c.circular_shift_bp) }}]</b>
            </span>
            <span v-if="g.contigs.length > 24" class="more-chip">... 其余 {{ g.contigs.length - 24 }} 条</span>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.overview-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.ov-card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ov-card h4 {
  margin: 0;
  font-size: 13.5px;
  color: #0f172a;
}
.table-scroll {
  overflow-x: auto;
}
.ov-table {
  width: 100%;
  min-inline-size: 680px;
  border-collapse: collapse;
  font-size: 12px;
}
.ov-table th {
  text-align: left;
  padding: 8px 10px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  color: #475569;
}
.ov-table td {
  padding: 8px 10px;
  border-bottom: 1px solid #f1f5f9;
  color: #1e293b;
}
.mono {
  font-family: Consolas, monospace;
}
.genome-diag-grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.diag-box {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.diag-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.ref-tag {
  margin-left: 6px;
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--accent-blue);
  color: var(--bg-card);
  font-weight: 700;
}
.pair-kind-tag {
  margin-left: 6px;
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--bg-subtle);
  color: var(--text-muted);
  font-weight: 600;
}
.pair-kind-tag.cross {
  background: var(--tone-info-bg);
  color: var(--tone-info-fg);
}
.diag-meta {
  font-size: 11.5px;
  color: #64748b;
  margin-top: 2px;
}
.dl-reord-btn {
  border: 1px solid #2563eb;
  background: #fff;
  color: #2563eb;
  font-size: 11.5px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 5px;
  cursor: pointer;
}
.dl-reord-btn:hover {
  background: #eff6ff;
}
.contig-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.c-chip {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 4px;
  background: #fff;
  border: 1px solid #cbd5e1;
  color: #334155;
}
.c-chip.flipped {
  background: #fee2e2;
  border-color: #fca5a5;
  color: #991b1b;
}
.c-chip.unplaced {
  background: #fef3c7;
  border-color: #fcd34d;
  color: #92400e;
}
.more-chip {
  font-size: 11px;
  color: #64748b;
  padding: 2px 6px;
}
</style>
