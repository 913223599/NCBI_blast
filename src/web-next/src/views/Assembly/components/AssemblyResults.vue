<script setup lang="ts">
/**
 * AssemblyResults - 基因组组装结果看板 (紧凑精致版 + Contig 分段明细)
 */
import { ref, computed } from 'vue';
import { getActivePinia } from 'pinia';
import SendToMenu from '../../../components/common/SendToMenu.vue';
import TaskSampleLinkBadge from '../../../components/bio/TaskSampleLinkBadge.vue';
import type { SampleAnalysisLink } from '../../../stores/strain/types';
import { useI18n } from '../../../locales';
import type { ArtifactInput, WorkflowTargetModule } from '../../../stores/workflowBus';
import { downloadFileFromUrl, downloadFileFromText } from '../../../utils/fileDownloader';
import { copyTextToClipboard } from '../../../utils/clipboard';
import type { AssemblyResultData, AssemblyStats, AssemblyTaskItem, ContigDetailItem } from '../types';

const { t } = useI18n();
const hasActivePinia = Boolean(getActivePinia());

const props = defineProps<{
  task: AssemblyTaskItem;
  result: AssemblyResultData | null;
}>();

const emit = defineEmits<{
  (e: 'download'): void;
  (e: 'openFolder'): void;
}>();

const copiedName = ref<string | null>(null);

const stats = computed(() => {
  const rStats = props.result?.stats;
  const tResults = props.task?.results;

  // 优先选取有效数值 (>0)，防御某一方为 0 脏数据时的覆写
  const getSafeNum = (k: keyof AssemblyStats, defaultVal: number = 0): number => {
    const rVal = rStats ? Number(rStats[k]) : NaN;
    const tVal = tResults ? Number(tResults[k]) : NaN;
    if (!isNaN(rVal) && rVal > 0) return rVal;
    if (!isNaN(tVal) && tVal > 0) return tVal;
    if (!isNaN(rVal)) return rVal;
    if (!isNaN(tVal)) return tVal;
    return defaultVal;
  };

  const total_length = getSafeNum('total_length', 0);
  const contigs = getSafeNum('contigs', props.result?.contigs?.length || 1);
  const n50 = getSafeNum('n50', 0);
  const gc_percent = getSafeNum('gc_percent', 0.0);
  const avg_depth = getSafeNum('avg_depth', 0.0);
  const is_circular = Boolean(rStats?.is_circular ?? tResults?.is_circular ?? false);
  const rawCircularContigs = rStats?.circular_contigs ?? tResults?.circular_contigs;
  const circular_contigs =
    typeof rawCircularContigs === 'number' && !Number.isNaN(rawCircularContigs)
      ? rawCircularContigs
      : undefined;

  let max_contig_length = getSafeNum('max_contig_length', 0);
  if (max_contig_length <= 0) {
    if (props.result?.contigs && props.result.contigs.length > 0) {
      max_contig_length = Math.max(...props.result.contigs.map(c => c.length));
    } else if (contigs === 1) {
      max_contig_length = total_length;
    } else if (n50 > 0) {
      max_contig_length = n50;
    }
  }

  return {
    total_length,
    contigs,
    max_contig_length,
    n50,
    gc_percent,
    avg_depth,
    is_circular,
    circular_contigs,
  };
});

// Contig 列表 (优先从 result.contigs 获取)
const contigList = computed<ContigDetailItem[]>(() => {
  if (props.result?.contigs && props.result.contigs.length > 0) {
    return props.result.contigs;
  }
  // 兜底：仅在明确只有 1 条 contig 且总长度 > 0 时构造单片段
  if (stats.value.total_length > 0 && stats.value.contigs === 1) {
    return [{
      name: 'contig_1',
      header: 'contig_1',
      length: stats.value.total_length,
      gc_percent: stats.value.gc_percent,
      depth: stats.value.avg_depth,
      is_circular: stats.value.is_circular,
      length_ratio: 100.0
    }];
  }
  return [];
});

function formatNumber(num?: number): string {
  if (num === undefined || num === null) return '0';
  return Number(num).toLocaleString();
}

function formatKb(bp?: number): string {
  if (!bp) return '0 bp';
  if (bp >= 1000000) return `${(bp / 1000000).toFixed(2)} Mb`;
  if (bp >= 1000) return `${(bp / 1000).toFixed(1)} kb`;
  return `${bp} bp`;
}

const resolvedDurationSeconds = computed<number | null>(() => {
  const candidates = [props.result?.duration_seconds, props.task?.duration_seconds];
  for (const raw of candidates) {
    if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
      return raw;
    }
  }
  return null;
});

function formatDuration(seconds: number | null): string {
  if (seconds === null) return '--';
  if (seconds < 0.1) return '< 0.1s';
  if (seconds < 1) return `${seconds.toFixed(1)}s`;
  const totalSec = Math.round(seconds);
  if (totalSec < 60) return `${totalSec}s`;
  if (totalSec < 3600) {
    const mins = Math.floor(totalSec / 60);
    const remSec = totalSec % 60;
    return remSec > 0 ? `${mins}m ${remSec}s` : `${mins}m`;
  }
  const hours = Math.floor(totalSec / 3600);
  const remMins = Math.floor((totalSec % 3600) / 60);
  const remSec = totalSec % 60;
  if (remSec > 0) return `${hours}h ${remMins}m ${remSec}s`;
  if (remMins > 0) return `${hours}h ${remMins}m`;
  return `${hours}h`;
}

const formattedDuration = computed<string>(() => formatDuration(resolvedDurationSeconds.value));

const durationTooltip = computed<string>(() => {
  const sec = resolvedDurationSeconds.value;
  return sec !== null ? `${sec.toFixed(1)}s` : '';
});

async function copyFastaPath() {
  const p = props.result?.fasta_path;
  if (p) {
    await copyTextToClipboard(p);
  }
}

// 复制单个 Contig 序列
async function copyContig(c: ContigDetailItem) {
  const fastaText = c.sequence 
    ? `>${c.header || c.name}\n${c.sequence}\n`
    : `>${c.name} length=${c.length} gc=${c.gc_percent}%\n`;
  const ok = await copyTextToClipboard(fastaText);
  if (!ok) return;
  copiedName.value = c.name;
  setTimeout(() => {
    if (copiedName.value === c.name) {
      copiedName.value = null;
    }
  }, 2000);
}

// 单独下载某个 Contig 的 FASTA 文件
async function downloadContig(c: ContigDetailItem) {
  if (!c || !c.name) return;
  const taskId = props.task?.id || props.result?.task_id;
  const filename = `${props.task.name || 'assembly'}_${c.name}.fasta`;

  if (taskId) {
    const downloadUrl = `/api/assembly/download/${taskId}/contig/${encodeURIComponent(c.name)}`;
    await downloadFileFromUrl(downloadUrl, filename);
    return;
  }
  // 兜底：若无 taskId 则纯前端导出
  const fastaText = c.sequence 
    ? `>${c.header || c.name}\n${c.sequence}\n`
    : `>${c.name} length=${c.length} gc=${c.gc_percent}%\n`;
  await downloadFileFromText(fastaText, filename);
}

const circularContigNames = computed<string[]>(() =>
  contigList.value.filter(c => Boolean(c.is_circular)).map(c => c.name)
);

const circularCount = computed<number>(() => {
  if (contigList.value.length > 0) {
    return circularContigNames.value.length;
  }
  if (stats.value.circular_contigs !== undefined) {
    return Math.max(0, Math.min(stats.value.contigs || 0, stats.value.circular_contigs));
  }
  return stats.value.is_circular && (stats.value.contigs || 0) <= 1 ? 1 : 0;
});

const topologyPill = computed<{
  label: string;
  title: string;
  variant: 'full' | 'partial';
} | null>(() => {
  const total = stats.value.contigs || contigList.value.length || 0;
  const circ = circularCount.value;
  if (circ <= 0) {
    if (stats.value.is_circular && total > 1) {
      return {
        label: t('assembly.results.has_circular'),
        title: `共 ${total} 条片段，包含环状片段，请查看下方 Contig 明细表的拓扑结构列`,
        variant: 'partial',
      };
    }
    return null;
  }
  if (total <= 1) {
    return {
      label: t('assembly.results.circular'),
      title: '单条序列已闭环为完整环状基因组',
      variant: 'full',
    };
  }
  const namesPreview =
    circularContigNames.value.length > 0
      ? `（${circularContigNames.value.slice(0, 5).join(', ')}${circularContigNames.value.length > 5 ? ' 等' : ''}）`
      : '';
  if (circ >= total) {
    return {
      label: t('assembly.results.all_circular', { circular: circ, total }),
      title: `全部 ${total} 条片段均为环状${namesPreview}`,
      variant: 'full',
    };
  }
  const linearCount = Math.max(0, total - circ);
  return {
    label: t('assembly.results.partial_circular', { circular: circ, total }),
    title: `共 ${total} 条片段：${circ} 条环状${namesPreview}，${linearCount} 条线性`,
    variant: 'partial',
  };
});

const contigsHint = computed<string>(() => {
  const total = stats.value.contigs || contigList.value.length || 0;
  const circ = circularCount.value;
  if (total <= 1) {
    return circ > 0 ? '单条全长闭环' : '单条线性序列';
  }
  if (circ > 0) {
    return `${circ} 条环状 / ${Math.max(0, total - circ)} 条线性`;
  }
  return '多片段集合';
});

const checkvInfo = computed(() => {
  const cv = props.result?.checkv;
  if (!cv) return null;
  const quality = cv.quality || cv.checkv_quality;
  if (!quality && cv.completeness == null) return null;
  const mapCount = cv.contigs ? Object.keys(cv.contigs).length : 0;
  const evaluatedCount =
    typeof cv.evaluated_count === 'number' && cv.evaluated_count > 0
      ? cv.evaluated_count
      : mapCount;
  return {
    contig_id: cv.contig_id || '',
    contig_length: cv.contig_length ?? 0,
    quality: quality || 'Not-determined',
    completeness: cv.completeness,
    contamination: cv.contamination ?? 0,
    viral_genes: cv.viral_genes ?? 0,
    host_genes: cv.host_genes ?? 0,
    miuvig_quality: cv.miuvig_quality || '--',
    evaluated_count: evaluatedCount,
  };
});

const checkvContigsMap = computed<Record<string, NonNullable<AssemblyResultData['checkv']>>>(() => {
  const cvMap = props.result?.checkv?.contigs;
  if (!cvMap || typeof cvMap !== 'object') return {};
  return cvMap;
});

const hasCheckvPerContig = computed<boolean>(
  () => Object.keys(checkvContigsMap.value).length > 0
);

function getContigCheckv(name: string) {
  return checkvContigsMap.value[name] || null;
}

function getCheckvQualityClass(quality?: string): string {
  const q = (quality || '').toLowerCase();
  if (q === 'complete' || q === 'high-quality') return 'cv-high';
  if (q === 'medium-quality') return 'cv-mid';
  if (q === 'low-quality') return 'cv-low';
  return 'cv-na';
}

function formatContigCheckvTitle(name: string): string {
  const rec = getContigCheckv(name);
  if (!rec) return '';
  const parts = [
    `片段: ${name}`,
    `等级: ${rec.checkv_quality || rec.quality || 'Not-determined'}`,
    rec.completeness != null ? `完整度: ${rec.completeness}%` : '完整度: N/A',
    `污染度: ${rec.contamination ?? 0}%`,
    `病毒/宿主基因: ${rec.viral_genes ?? 0} / ${rec.host_genes ?? 0}`,
  ];
  if (rec.completeness_method) parts.push(`方法: ${rec.completeness_method}`);
  if (rec.provirus === 'Yes') parts.push('含前噬菌体区域 (Provirus)');
  if (rec.warnings) parts.push(`提示: ${rec.warnings}`);
  return parts.join(' | ');
}

const phageRefinement = computed(() => props.result?.phage_refinement || null);

async function downloadStandardizedFasta() {
  const taskId = props.task?.id || props.result?.task_id;
  if (!taskId) return;
  const filename = `${props.task.name || taskId}_phage_standardized.fasta`;
  await downloadFileFromUrl(`/api/assembly/download/${encodeURIComponent(taskId)}/standardized`, filename);
}

async function exportHtmlReport() {
  const taskId = props.task?.id || props.result?.task_id;
  if (!taskId) return;
  const filename = `${props.task.name || taskId}_assembly_report.html`;
  await downloadFileFromUrl(`/api/assembly/report/${encodeURIComponent(taskId)}/export?format=html`, filename);
}

const assemblySendTargets: WorkflowTargetModule[] = [
  'annotation',
  'synteny',
  'phage_discovery',
  'phage_structure',
  'viewer',
  'studio_genome_map',
  'studio_synteny',
];

const linkedSampleId = ref<string>('');

function onSampleLinksChanged(links: SampleAnalysisLink[]): void {
  linkedSampleId.value = links[0]?.sample_id || '';
}

const engineDisplayLabel = computed<string>(() => {
  const statsEng = props.result?.stats?.engine || props.task?.results?.engine;
  const statsVer = props.result?.stats?.engine_version || props.task?.results?.engine_version;
  const cfgEng = String(props.task?.config?.params?.engine || props.task?.config?.engine || '').toLowerCase();
  if (statsEng && statsEng.toLowerCase().includes('spades')) {
    return statsVer ? `SPAdes v${statsVer}` : 'SPAdes';
  }
  if (cfgEng === 'spades') {
    return statsVer ? `SPAdes v${statsVer}` : 'SPAdes';
  }
  return 'NGCS';
});

const assemblyFastaArtifact = computed<ArtifactInput>(() => {
  const fastaPath =
    (props.result?.standardized_fasta_exists && props.result?.standardized_fasta_path) ||
    props.result?.fasta_path ||
    undefined;
  const fallbackSeq = !fastaPath
    ? contigList.value
        .filter((c) => Boolean(c.sequence))
        .map((c) => `>${c.header || c.name}\n${c.sequence}`)
        .join('\n')
    : '';
  const taskName = props.task.name || props.task.id || 'assembly';
  return {
    kind: 'fasta',
    label: `${taskName}.fasta`,
    sourceModule: 'assembly',
    sourceTaskId: props.task.id || props.result?.task_id,
    sampleId: linkedSampleId.value || props.task.sample_id || undefined,
    filePath: fastaPath,
    fastaPath,
    sequenceText: fallbackSeq || undefined,
    metadata: {
      taskName,
      sampleType: props.task.sample_type,
      tech: props.task.tech,
      stats: props.result?.stats || props.task.results || undefined,
    },
  };
});

const canSendAssemblyFasta = computed(() =>
  Boolean(props.result?.fasta_path || props.result?.fasta_exists || assemblyFastaArtifact.value.sequenceText)
);
</script>

<template>
  <div class="assembly-compact-container">
    <!-- 顶部紧凑综合状态条 -->
    <div class="results-header-card">
      <div class="header-left">
        <div class="status-badge-circle">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#16a34a" stroke-width="2.5">
            <polyline points="20 6 9 17 4 12" />
          </svg>
        </div>
        <div class="header-info">
          <div class="title-line">
            <h2 class="task-title">{{ task.name }}</h2>
            <span class="pill-success">{{ t('assembly.results.completed') }}</span>
            <span
              v-if="topologyPill"
              data-testid="assembly-topology-pill"
              class="pill-circular"
              :class="{ 'is-partial': topologyPill.variant === 'partial' }"
              :title="topologyPill.title"
            >
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                <circle cx="12" cy="12" r="10" />
              </svg>
              {{ topologyPill.label }}
            </span>
            <TaskSampleLinkBadge
              v-if="hasActivePinia && (task.id || result?.task_id)"
              module="assembly"
              :task-id="task.id || result?.task_id || ''"
              :task-name="task.name || task.id || ''"
              :sample-type-hint="task.sample_type || ''"
              :result-path="result?.fasta_path || ''"
              :summary="(result?.stats as Record<string, unknown> | undefined) || null"
              @links-changed="onSampleLinksChanged"
            />
          </div>
          <div class="meta-line">
            <span>{{ t('assembly.results.engine') }}: <b>{{ engineDisplayLabel }}</b></span>
            <span class="dot">·</span>
            <span>{{ t('assembly.results.platform') }}: <b>{{ task.tech || 'NGS' }}</b></span>
            <span class="dot">·</span>
            <span>{{ t('assembly.results.type') }}: <b>{{ task.sample_type || 'BACTERIA' }}</b></span>
            <span class="dot">·</span>
            <span :title="durationTooltip">{{ t('assembly.results.duration') }}: <b data-testid="assembly-duration-value">{{ formattedDuration }}</b></span>
          </div>
        </div>
      </div>

      <div class="header-right">
        <SendToMenu
          v-if="hasActivePinia"
          data-testid="assembly-send-to-menu"
          :artifact="assemblyFastaArtifact"
          :targets="assemblySendTargets"
          :disabled="!canSendAssemblyFasta"
          label="流转至..."
          compact
        />
        <button
          type="button"
          class="btn-secondary"
          data-testid="assembly-export-report-btn"
          @click="exportHtmlReport"
        >
          <span>导出 HTML 报告</span>
        </button>
        <button type="button" class="btn-secondary" @click="emit('openFolder')" :title="t('assembly.results.open_folder_title')">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
          </svg>
          <span>{{ t('assembly.results.open_folder') }}</span>
        </button>
        <button type="button" class="btn-primary" @click="emit('download')">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="7 10 12 15 17 10" />
            <line x1="12" y1="15" x2="12" y2="3" />
          </svg>
          <span>{{ t('assembly.results.download_fasta') }}</span>
        </button>
      </div>
    </div>

    <!-- 紧凑型 5 宫格核心指标网格 -->
    <div class="compact-metrics-grid">
      <!-- 1. Contigs 数量 -->
      <div class="c-metric-card border-blue">
        <span class="c-label">{{ t('assembly.results.metric.contigs') }}</span>
        <div class="c-val-box">
          <span class="c-val">{{ stats.contigs || 1 }}</span>
          <span class="c-unit">片段</span>
        </div>
        <span class="c-hint">{{ contigsHint }}</span>
      </div>

      <!-- 2. 基因组总长度 -->
      <div class="c-metric-card border-emerald">
        <span class="c-label">{{ t('assembly.results.metric.total_len') }}</span>
        <div class="c-val-box">
          <span class="c-val">{{ formatNumber(stats.total_length) }}</span>
          <span class="c-unit">bp</span>
        </div>
        <span class="c-hint">约 {{ formatKb(stats.total_length) }}</span>
      </div>

      <!-- 3. 最长 Contig 长度 -->
      <div class="c-metric-card border-cyan">
        <span class="c-label">{{ t('assembly.results.metric.max_contig') }}</span>
        <div class="c-val-box">
          <span class="c-val">{{ formatNumber(stats.max_contig_length) }}</span>
          <span class="c-unit">bp</span>
        </div>
        <span class="c-hint">单片段峰值 {{ formatKb(stats.max_contig_length) }}</span>
      </div>

      <!-- 4. N50 连续性 -->
      <div class="c-metric-card border-purple">
        <span class="c-label">{{ t('assembly.results.metric.n50') }}</span>
        <div class="c-val-box">
          <span class="c-val">{{ formatNumber(stats.n50) }}</span>
          <span class="c-unit">bp</span>
        </div>
        <span class="c-hint">评价 {{ formatKb(stats.n50) }}</span>
      </div>

      <!-- 5. GC 含量 -->
      <div class="c-metric-card border-amber">
        <span class="c-label">{{ t('assembly.results.metric.gc') }}</span>
        <div class="c-val-box">
          <span class="c-val">{{ stats.gc_percent || 0 }}</span>
          <span class="c-unit">%</span>
        </div>
        <span class="c-hint">G+C 碱基占比</span>
      </div>
    </div>

    <div v-if="checkvInfo" class="checkv-summary-banner" data-testid="assembly-checkv-banner">
      <span class="checkv-banner-title">CheckV 噬菌体基因组质控:</span>
      <span v-if="checkvInfo.contig_id" class="checkv-target">
        代表片段 {{ checkvInfo.contig_id }}<template v-if="checkvInfo.contig_length > 0"> ({{ formatKb(checkvInfo.contig_length) }})</template>
      </span>
      <span class="checkv-pill">{{ checkvInfo.quality }}</span>
      <span v-if="checkvInfo.completeness != null" class="checkv-meta">完整度 {{ checkvInfo.completeness }}%</span>
      <span class="checkv-meta">污染度 {{ checkvInfo.contamination }}%</span>
      <span class="checkv-meta">病毒/宿主基因 {{ checkvInfo.viral_genes }} / {{ checkvInfo.host_genes }}</span>
      <span class="checkv-meta">MIUViG {{ checkvInfo.miuvig_quality }}</span>
      <span v-if="checkvInfo.evaluated_count > 1" class="checkv-eval-count">已逐条评估 {{ checkvInfo.evaluated_count }} 条（详见下表）</span>
    </div>

    <div
      v-if="phageRefinement"
      class="phage-refinement-banner"
      data-testid="assembly-phage-refinement-banner"
    >
      <div class="pr-header">
        <strong>噬菌体前后处理精修</strong>
        <button
          v-if="result?.standardized_fasta_exists"
          type="button"
          class="btn-copy"
          data-testid="download-standardized-fasta-btn"
          @click="downloadStandardizedFasta"
        >
          下载起点标准化 FASTA
        </button>
      </div>
      <div class="pr-chips">
        <span v-if="phageRefinement.preprocess?.host_filter?.enabled" class="pr-chip">
          去宿主 ({{ phageRefinement.preprocess.host_filter.method }}): 剔除
          {{ phageRefinement.preprocess.host_filter.host_removed_reads }} /
          {{ phageRefinement.preprocess.host_filter.input_reads }} 条
          ({{ phageRefinement.preprocess.host_filter.host_ratio_pct }}%)
        </span>
        <span v-if="phageRefinement.preprocess?.downsample?.triggered" class="pr-chip">
          高深度下采样: {{ phageRefinement.preprocess.downsample.estimated_depth_before }}x ->
          {{ phageRefinement.preprocess.downsample.estimated_depth_after }}x
        </span>
        <span v-if="phageRefinement.postprocess?.packaging" class="pr-chip">
          包装机制: {{ phageRefinement.postprocess.packaging.strategy }}
          ({{ phageRefinement.postprocess.packaging.confidence }})
        </span>
        <span v-if="phageRefinement.postprocess?.circularity" class="pr-chip">
          环化校验:
          {{ phageRefinement.postprocess.circularity.verified_circular ? '已证实' : '未证实' }}
          (跨接 {{ phageRefinement.postprocess.circularity.spanning_reads }} 条 /
          DTR 裁剪 {{ phageRefinement.postprocess.circularity.dtr_trimmed_bp }} bp)
        </span>
        <span v-if="phageRefinement.postprocess?.reorientation" class="pr-chip">
          起点旋转: {{ phageRefinement.postprocess.reorientation.rotated_contigs }} 条 Contig
          ({{ phageRefinement.postprocess.reorientation.method }})
        </span>
      </div>
    </div>

    <!-- 紧凑型 Contig 片段明细表格 -->
    <div v-if="contigList.length > 0" class="contigs-table-card">
      <div class="table-header-row">
        <div class="table-title">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2">
            <line x1="8" y1="6" x2="21" y2="6"></line>
            <line x1="8" y1="12" x2="21" y2="12"></line>
            <line x1="8" y1="18" x2="21" y2="18"></line>
            <line x1="3" y1="6" x2="3.01" y2="6"></line>
            <line x1="3" y1="12" x2="3.01" y2="12"></line>
            <line x1="3" y1="18" x2="3.01" y2="18"></line>
          </svg>
          <span>{{ t('assembly.results.table_title') }}</span>
          <span class="count-badge">{{ t('assembly.results.table_count', { count: contigList.length }) }}</span>
        </div>
      </div>

      <div class="table-wrapper scroll-v">
        <table class="contigs-table">
          <thead>
            <tr>
              <th :style="{ width: hasCheckvPerContig ? '19%' : '22%' }">{{ t('assembly.results.col.name') }}</th>
              <th :style="{ width: hasCheckvPerContig ? '23%' : '28%' }">{{ t('assembly.results.col.length') }}</th>
              <th :style="{ width: hasCheckvPerContig ? '9%' : '14%' }">{{ t('assembly.results.col.gc') }}</th>
              <th :style="{ width: hasCheckvPerContig ? '11%' : '14%' }">{{ t('assembly.results.col.depth') }}</th>
              <th :style="{ width: hasCheckvPerContig ? '11%' : '12%' }">{{ t('assembly.results.col.topo') }}</th>
              <th v-if="hasCheckvPerContig" style="width: 17%;">CheckV 质控</th>
              <th style="width: 10%; text-align: right;">{{ t('assembly.results.col.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(c, idx) in contigList" :key="c.name">
              <td class="col-name">
                <span class="idx-tag">#{{ idx + 1 }}</span>
                <span class="name-text" :title="c.name">{{ c.name }}</span>
              </td>
              <td class="col-len">
                <div class="len-info">
                  <span class="len-num">{{ formatNumber(c.length) }} bp</span>
                  <div class="mini-bar-wrap">
                    <div class="mini-bar-fill" :style="{ width: `${Math.max(4, c.length_ratio)}%` }"></div>
                  </div>
                  <span class="len-ratio">{{ c.length_ratio }}%</span>
                </div>
              </td>
              <td class="col-gc">
                <span class="gc-val">{{ c.gc_percent }}%</span>
              </td>
              <td class="col-depth">
                <span 
                  class="depth-badge"
                  :class="{
                    'depth-high': c.depth >= 100,
                    'depth-mid': c.depth >= 30 && c.depth < 100,
                    'depth-low': c.depth > 0 && c.depth < 30,
                    'depth-unknown': !(c.depth > 0)
                  }"
                  :title="c.depth >= 100
                    ? '高测序深度 (主染色体/核心靶序列)'
                    : (c.depth >= 30
                      ? '中等测序深度'
                      : (c.depth > 0
                        ? '低测序深度 (背景杂质/宿主残余)'
                        : (stats.avg_depth > 0 ? `未获取到单片段独立深度 (全局平均 ${stats.avg_depth.toFixed(1)}x)` : '未获取到单片段测序深度')))"
                >
                  {{ c.depth > 0 ? `${c.depth.toFixed(1)}x` : '-' }}
                </span>
              </td>
              <td class="col-topo">
                <span v-if="c.is_circular" class="topo-circ">环状 Circular</span>
                <span v-else class="topo-linear">线性 Linear</span>
              </td>
              <td v-if="hasCheckvPerContig" class="col-checkv">
                <template v-if="getContigCheckv(c.name)">
                  <span
                    class="cv-badge"
                    :class="getCheckvQualityClass(getContigCheckv(c.name)?.checkv_quality || getContigCheckv(c.name)?.quality)"
                    :title="formatContigCheckvTitle(c.name)"
                  >
                    {{ getContigCheckv(c.name)?.checkv_quality || getContigCheckv(c.name)?.quality || 'Not-determined' }}
                  </span>
                  <span
                    v-if="checkvInfo?.contig_id === c.name"
                    class="cv-primary-tag"
                    title="顶部 CheckV 汇总条对应的代表片段"
                  >代表</span>
                </template>
                <span v-else class="cv-badge cv-na">-</span>
              </td>
              <td class="col-actions">
                <div class="action-btn-group">
                  <button type="button" 
                    class="act-btn" 
                    :class="{ 'is-copied': copiedName === c.name }"
                    @click="copyContig(c)" 
                    :title="copiedName === c.name ? '已复制序列' : '复制 FASTA 序列'"
                  >
                    <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                      <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                    </svg>
                    <span>{{ copiedName === c.name ? '已复制' : '复制' }}</span>
                  </button>
                  <button type="button" 
                    class="act-btn icon-only" 
                    @click="downloadContig(c)" 
                    title="单独下载该片段 FASTA"
                  >
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                      <polyline points="7 10 12 15 17 10" />
                      <line x1="12" y1="15" x2="12" y2="3" />
                    </svg>
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 紧凑型 FASTA 路径与复制条 -->
    <div v-if="result?.fasta_path" class="compact-path-strip">
      <span class="path-title">产物文件:</span>
      <span class="path-value" :title="result.fasta_path">{{ result.fasta_path }}</span>
      <button type="button" class="btn-copy" @click="copyFastaPath" title="复制文件路径">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
        </svg>
        <span>复制路径</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.assembly-compact-container {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
}

/* 顶部信息条 */
.results-header-card {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  box-shadow: 0 1px 2px rgba(0,0,0,0.02);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.status-badge-circle {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  background: #dcfce7;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.header-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.title-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.task-title {
  font-size: 1rem;
  font-weight: 700;
  color: #0f172a;
  margin: 0;
}

.pill-success {
  background: #dcfce7;
  color: #15803d;
  font-size: 0.68rem;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
}

.pill-circular {
  background: #eff6ff;
  color: #2563eb;
  font-size: 0.68rem;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.pill-circular.is-partial {
  background: #fef3c7;
  color: #92400e;
}

.meta-line {
  font-size: 0.72rem;
  color: #64748b;
  display: flex;
  align-items: center;
  gap: 6px;
}
.meta-line b { color: #334155; }
.dot { color: #cbd5e1; }

.header-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.btn-secondary {
  height: 30px;
  padding: 0 10px;
  border-radius: 6px;
  background: #f8fafc;
  color: #334155;
  border: 1px solid #cbd5e1;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  transition: all 0.15s;
}
.btn-secondary:hover {
  background: #f1f5f9;
  color: #0f172a;
  border-color: #94a3b8;
}

.btn-primary {
  height: 30px;
  padding: 0 12px;
  border-radius: 6px;
  background: #2563eb;
  color: white;
  border: none;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  transition: all 0.15s;
}
.btn-primary:hover {
  background: #1d4ed8;
}

/* 紧凑 5 宫格网格 (一行自适应横排) */
.compact-metrics-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

@media (max-width: 1100px) {
  .compact-metrics-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@media (max-width: 700px) {
  .compact-metrics-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.c-metric-card {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  border-left-width: 3px;
}

.border-blue { border-left-color: #3b82f6; }
.border-emerald { border-left-color: #10b981; }
.border-cyan { border-left-color: #06b6d4; }
.border-purple { border-left-color: #8b5cf6; }
.border-amber { border-left-color: #f59e0b; }
.border-indigo { border-left-color: #6366f1; }

.c-label {
  font-size: 0.7rem;
  font-weight: 600;
  color: #64748b;
}

.c-val-box {
  display: flex;
  align-items: baseline;
  gap: 4px;
}

.c-val {
  font-family: 'JetBrains Mono', monospace;
  font-size: 1.12rem;
  font-weight: 800;
  color: #0f172a;
}

.c-unit {
  font-size: 0.7rem;
  color: #64748b;
  font-weight: 500;
}

.c-hint {
  font-size: 0.65rem;
  color: #94a3b8;
}

/* Contig 列表表格卡片 */
.contigs-table-card {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.table-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.table-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 0.82rem;
  font-weight: 700;
  color: #1e293b;
}

.count-badge {
  font-size: 0.68rem;
  font-weight: 500;
  color: #64748b;
  background: #f1f5f9;
  padding: 1px 6px;
  border-radius: 4px;
}

.table-wrapper {
  max-height: 240px;
  overflow-y: auto;
  border: 1px solid #f1f5f9;
  border-radius: 6px;
}

.contigs-table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
  font-size: 0.75rem;
}

.contigs-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
  padding: 6px 10px;
  position: sticky;
  top: 0;
  z-index: 1;
  border-bottom: 1px solid #e2e8f0;
  font-size: 0.7rem;
}

.contigs-table td {
  padding: 6px 10px;
  border-bottom: 1px solid #f8fafc;
  vertical-align: middle;
}

.contigs-table tr:hover {
  background: #f8fafc;
}

.col-name {
  display: flex;
  align-items: center;
  gap: 6px;
}

.idx-tag {
  font-size: 0.65rem;
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  color: #94a3b8;
  background: #f1f5f9;
  padding: 1px 4px;
  border-radius: 3px;
}

.name-text {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.len-info {
  display: flex;
  align-items: center;
  gap: 8px;
}

.len-num {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 600;
  color: #0f172a;
  min-width: 75px;
}

.mini-bar-wrap {
  flex: 1;
  max-width: 70px;
  height: 5px;
  background: #e2e8f0;
  border-radius: 3px;
  overflow: hidden;
}

.mini-bar-fill {
  height: 100%;
  background: linear-gradient(90deg, #3b82f6, #06b6d4);
  border-radius: 3px;
}

.len-ratio {
  font-size: 0.68rem;
  color: #64748b;
  min-width: 38px;
  text-align: right;
  font-family: 'JetBrains Mono', monospace;
}

.gc-val {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 600;
  color: #334155;
}

.depth-badge {
  font-family: 'JetBrains Mono', monospace;
  font-size: 0.7rem;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  display: inline-block;
}

.depth-high {
  color: #4f46e5;
  background: #eef2ff;
  border: 1px solid #e0e7ff;
}

.depth-mid {
  color: #0284c7;
  background: #f0f9ff;
  border: 1px solid #e0f2fe;
}

.depth-low {
  color: #64748b;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
}

.depth-unknown {
  color: #94a3b8;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.topo-circ {
  color: #2563eb;
  background: #eff6ff;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.65rem;
  font-weight: 600;
}

.topo-linear {
  color: #64748b;
  background: #f1f5f9;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 0.65rem;
}

.action-btn-group {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
}

.act-btn {
  height: 22px;
  padding: 0 6px;
  border-radius: 4px;
  background: white;
  border: 1px solid #cbd5e1;
  font-size: 0.68rem;
  color: #334155;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  transition: all 0.15s;
}

.act-btn.icon-only {
  padding: 0 5px;
}

.act-btn:hover {
  background: #f1f5f9;
  color: #2563eb;
  border-color: #93c5fd;
}

.act-btn.is-copied {
  background: #dcfce7;
  color: #15803d;
  border-color: #86efac;
}

/* 紧凑路径栏 */
.compact-path-strip {
  display: flex;
  align-items: center;
  gap: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 5px 10px;
}

.path-title {
  font-size: 0.7rem;
  font-weight: 600;
  color: #475569;
  white-space: nowrap;
}

.path-value {
  font-family: 'JetBrains Mono', monospace;
  font-size: 0.7rem;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}

.btn-copy {
  background: white;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  padding: 2px 6px;
  font-size: 0.68rem;
  color: #475569;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}
.btn-copy:hover {
  background: #f1f5f9;
  color: #2563eb;
  border-color: #93c5fd;
}

.checkv-summary-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  background: #ecfeff;
  border: 1px solid #a5f3fc;
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 0.74rem;
  color: #0e7490;
}

.checkv-banner-title {
  font-weight: 700;
}

.checkv-pill {
  background: #0891b2;
  color: #ffffff;
  border-radius: 999px;
  padding: 1px 8px;
  font-weight: 700;
  font-size: 0.7rem;
}

.checkv-target {
  font-family: 'JetBrains Mono', monospace;
  font-weight: 700;
  background: #ffffff;
  border: 1px solid #a5f3fc;
  color: #0e7490;
  border-radius: 4px;
  padding: 1px 6px;
  font-size: 0.69rem;
}

.checkv-eval-count {
  color: #155e75;
  font-size: 0.69rem;
}

.col-checkv {
  white-space: nowrap;
}

.cv-badge {
  display: inline-block;
  font-size: 0.65rem;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
}

.cv-high {
  color: #0f766e;
  background: #ccfbf1;
}

.cv-mid {
  color: #92400e;
  background: #fef3c7;
}

.cv-low {
  color: #b91c1c;
  background: #fee2e2;
}

.cv-na {
  color: #64748b;
  background: #f1f5f9;
}

.cv-primary-tag {
  margin-left: 4px;
  display: inline-block;
  font-size: 0.62rem;
  font-weight: 700;
  color: #0e7490;
  background: #cffafe;
  border: 1px solid #67e8f9;
  padding: 0 4px;
  border-radius: 3px;
}

.checkv-meta {
  font-weight: 600;
}

.phage-refinement-banner {
  display: flex;
  flex-direction: column;
  gap: 6px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 6px;
  padding: 8px 12px;
  font-size: 0.74rem;
  color: #166534;
}

.pr-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pr-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.pr-chip {
  background: #ffffff;
  border: 1px solid #bbf7d0;
  border-radius: 999px;
  padding: 2px 8px;
  font-weight: 600;
}
</style>
