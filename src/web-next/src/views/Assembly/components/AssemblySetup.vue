<script setup lang="ts">
/**
 * AssemblySetup - 基因组拼接配置与数据上传面板 (纯净智能识别版)
 */
import { ref, computed, onMounted, getCurrentInstance } from 'vue';
import { getBridge } from '../../../bridge';
import { apiGet } from '../../../bridge/electron-bridge';
import { useAppStore } from '../../../stores/app';
import { useI18n } from '../../../locales';
import { BioAlertBanner } from '../../../components/ui';
import type {
  AssemblyEngineId,
  AssemblyEngineOption,
  AssemblyRunParams,
  SpadesAssemblyMode,
  SpadesLongReadType,
} from '../types';
import {
  extractCleanSampleName,
  inferTechAndType,
  type SampleBioType,
  type SequencingTech,
  type AssemblyMode,
} from '../utils/sampleInference';
import { createLogger } from '../../../utils/logger'
const logger = createLogger('AssemblySetup')
const appStore = useAppStore()

const { t } = useI18n();

defineProps<{
  isRunning: boolean;
  isBusy: boolean;
}>();

const emit = defineEmits<{
  (e: 'run', params: AssemblyRunParams): void;
}>();

// 基础参数
const taskName = ref<string>(`Assembly_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}`);
const engine = ref<AssemblyEngineId>('ngcs');
const sampleType = ref<SampleBioType>('BACTERIA');
const tech = ref<SequencingTech>('ILLUMINA');
const mode = ref<AssemblyMode>('isolate');
const threads = ref<number>(Math.max(2, (navigator.hardwareConcurrency || 8) - 2));

// SPAdes 4.3 专属参数
const spadesMode = ref<SpadesAssemblyMode>('isolate');
const spadesFrugal = ref<boolean>(false);
const spadesKList = ref<string>('auto');
const spadesMemoryGb = ref<number>(16);
const spadesCovCutoff = ref<string>('off');
const spadesOnlyAssembler = ref<boolean>(false);
const spadesUseScaffolds = ref<boolean>(true);
const spadesLongReadType = ref<SpadesLongReadType>('auto');

const engineOptions = ref<AssemblyEngineOption[]>([
  {
    id: 'ngcs',
    name: 'NGCS',
    label: 'NGCS 内置引擎',
    ready: true,
    installed: true,
    version: 'C++20',
    supported_techs: ['ILLUMINA', 'NANOPORE', 'PACBIO_HIFI', 'HYBRID'],
    description: '支持二代短读长、三代长读长与混合组装',
  },
  {
    id: 'spades',
    name: 'SPAdes',
    label: 'SPAdes 拼接引擎',
    ready: false,
    installed: false,
    version: '',
    recommended_version: '4.3.0',
    supports_frugal: false,
    supported_techs: ['ILLUMINA', 'HYBRID'],
    description: '支持二代短读长与混合组装（含 --frugal 省内存模式）',
  },
]);

const spadesEngineInfo = computed(
  () => engineOptions.value.find((item) => item.id === 'spades') || null
);

const isSpades = computed(() => engine.value === 'spades');
const isSpadesUnsupportedTech = computed(
  () => isSpades.value && (tech.value === 'NANOPORE' || tech.value === 'PACBIO_HIFI')
);
const isSpadesMetaFamily = computed(() =>
  ['meta', 'metaplasmid', 'metaviral', 'rnaviral'].includes(spadesMode.value)
);

const vueInstance = getCurrentInstance();

function goToSpadesUpdater() {
  const router = vueInstance?.appContext?.config?.globalProperties?.$router as
    | { push?: (target: { path: string; query?: Record<string, string> }) => void }
    | undefined;
  if (router?.push) {
    router.push({ path: '/settings', query: { panel: 'update' } });
  }
}

async function loadAvailableEngines() {
  try {
    const res = await apiGet<{
      engines?: AssemblyEngineOption[];
      data?: { engines?: AssemblyEngineOption[] };
    }>('/api/assembly/engines');
    const list = res?.data?.engines || res?.engines;
    if (Array.isArray(list) && list.length > 0) {
      engineOptions.value = list;
    }
  } catch (err) {
    logger.debug('获取可用拼接引擎列表失败，保留默认配置:', err);
  }
}

onMounted(() => {
  void loadAvailableEngines();
});

const showAdvanced = ref<boolean>(false);
const minContigLength = ref<number>(500);
const minReadLength = ref<number>(1000);
const minContainmentIdentity = ref<number | null>(null);
const maxReads = ref<number | null>(null);
const enableQC = ref<boolean>(true);
const scaffoldGaps = ref<boolean>(false);
const enablePolypolish = ref<boolean>(false);
const metaConsensus = ref<boolean>(false);
const enableHostFilter = ref<boolean>(false);
const hostFastaFile = ref<FileSlotItem | null>(null);
const enableDepthDownsample = ref<boolean>(false);
const targetDepth = ref<number>(300);
const estimatedGenomeBp = ref<number>(50000);
const enablePhagePostprocess = ref<boolean>(true);

// 提交防抖加锁状态
const isSubmitting = ref<boolean>(false);

interface FileSlotItem {
  name: string;
  path: string;
  size?: number;
}

// 测序文件状态 (支持二代短读长双端 R1/R2 与三代长读长 Long Reads)
const r1File = ref<FileSlotItem | null>(null);
const r2File = ref<FileSlotItem | null>(null);
const longReadsFile = ref<FileSlotItem | null>(null);
const activeSlotTarget = ref<'all' | 'r1' | 'r2' | 'lr'>('all');
const isDragging = ref<boolean>(false);
const autoDetectedSummary = ref<string | null>(null);

// 是否可以提交
const canSubmit = computed(() => {
  if (isSubmitting.value || !taskName.value.trim()) return false;
  if (isSpadesUnsupportedTech.value) return false;
  if (isSpades.value && spadesEngineInfo.value && !spadesEngineInfo.value.ready) return false;
  if (tech.value === 'HYBRID') {
    return !!r1File.value && !!longReadsFile.value;
  }
  return !!r1File.value;
});

// 处理文件拖拽放置
async function handleFileDrop(e: DragEvent) {
  isDragging.value = false;
  if (!e.dataTransfer || !e.dataTransfer.files || e.dataTransfer.files.length === 0) return;

  const files = Array.from(e.dataTransfer.files);
  await processIncomingFiles(files);
}

// 打开指定槽位的文件选择器
function openSlotPicker(slot: 'all' | 'r1' | 'r2' | 'lr' = 'all') {
  activeSlotTarget.value = slot;
  handleDropzoneClick();
}

// 通过点击上传区域
async function handleDropzoneClick() {
  const isElectron = !!window.electronAPI;
  if (isElectron) {
    try {
      const bridge = getBridge();
      const paths = await bridge.request_file_load(['fastq', 'fq', 'gz', 'fasta', 'fa', 'fna', 'zip'], true);
      if (paths && paths.length > 0) {
        processPathList(paths);
        return;
      }
    } catch (e) {
      logger.warn('原生对话框调用失败，回退至 input 选择:', e);
    }
  }
  document.getElementById('assembly-file-input')?.click();
}

// 通过 input 选择文件
async function handleFileSelect(e: Event) {
  const target = e.target as HTMLInputElement;
  if (!target || !target.files || target.files.length === 0) return;

  const files = Array.from(target.files);
  await processIncomingFiles(files);
  target.value = '';
}

// 统一解析 File 对象的物理路径 (优先 Electron 真实路径，次选自动上传)
async function resolveFileItem(file: File): Promise<{ name: string; path: string; size: number } | null> {
  const name = file.name;
  const size = file.size;

  // 1. Electron 桌面端原生获取真实路径
  const localPath = window.electronAPI?.getPathForFile?.(file) || (file as File & { path?: string }).path || '';
  if (localPath && (localPath.includes('/') || localPath.includes('\\'))) {
    return { name, path: localPath, size };
  }

  // 2. 纯 Web 环境或未能直接读取物理路径：自动上传至后端临时目录
  try {
    const bridge = getBridge();
    const res = await bridge.upload_file(file);
    if (res && res.success && res.path) {
      return { name, path: res.path, size };
    }
    appStore.showNotification(`上传文件 "${name}" 失败，请重试`, 'error');
  } catch (err) {
    logger.error('上传测序文件失败:', err);
    appStore.showNotification(`上传文件 "${name}" 失败`, 'error');
  }

  return null;
}

// 处理物理路径列表 (来自 Electron 原生文件选择对话框)
function processPathList(paths: string[]) {
  if (!paths || paths.length === 0) return;
  const fileItems = paths.map(p => {
    const name = p.split(/[/\\]/).pop() || p;
    return { name, path: p, size: 0 };
  });

  assignFileSlots(fileItems);
}

// 智能分析并分配 R1 / R2 / LR 文件 (从 File[] 解析)
async function processIncomingFiles(files: File[]) {
  if (!files || files.length === 0) return;

  const resolvedItems = (await Promise.all(files.map(f => resolveFileItem(f)))).filter(
    (item): item is { name: string; path: string; size: number } => item !== null
  );
  if (resolvedItems.length > 0) {
    assignFileSlots(resolvedItems);
  }
}

// 分配槽位与推断
function assignFileSlots(items: Array<{ name: string; path: string; size: number }>) {
  if (!items || items.length === 0) return;

  // 1. 若为精确槽位选择触发
  if (activeSlotTarget.value === 'r1' && items[0]) {
    r1File.value = items[0];
    activeSlotTarget.value = 'all';
    return;
  }
  if (activeSlotTarget.value === 'r2' && items[0]) {
    r2File.value = items[0];
    activeSlotTarget.value = 'all';
    return;
  }
  if (activeSlotTarget.value === 'lr' && items[0]) {
    longReadsFile.value = items[0];
    activeSlotTarget.value = 'all';
    return;
  }
  activeSlotTarget.value = 'all';

  // 2. 如果仅有 1 个文件
  if (items.length === 1) {
    const f = items[0];
    if (!f) return;

    const nameLower = f.name.toLowerCase();
    const isLR = nameLower.includes('ont') || nameLower.includes('nanopore') || nameLower.includes('pacbio') || nameLower.includes('hifi') || nameLower.includes('long') || nameLower.includes('_lr') || nameLower.includes('.lr.');

    if (tech.value === 'HYBRID') {
      if (isLR) {
        longReadsFile.value = f;
      } else {
        r1File.value = f;
      }
      return;
    }

    r1File.value = f;
    r2File.value = null;
    longReadsFile.value = null;

    const cleanName = extractCleanSampleName(f.name);
    taskName.value = `${cleanName}_asm`;

    const { detectedTech, detectedSampleType, detectedMode } = inferTechAndType([{ name: f.name }], f.name);
    tech.value = detectedTech;
    sampleType.value = detectedSampleType;
    mode.value = detectedMode;

    const techLabel = detectedTech === 'HYBRID'
      ? '二代+三代混合组装 (Hybrid)'
      : (detectedTech === 'ILLUMINA'
        ? '二代短读长 (Illumina/MGI)'
        : (detectedTech === 'NANOPORE' ? '三代长读长 (Nanopore ONT)' : '三代 PacBio HiFi'));
    autoDetectedSummary.value = `已自动识别：${techLabel} · 样本名: ${cleanName} · 类型: ${detectedSampleType}`;
    return;
  }

  // 3. 多文件智能匹配: 尝试分类 R1 / R2 / Long Reads
  let foundR1: FileSlotItem | null = null;
  let foundR2: FileSlotItem | null = null;
  let foundLR: FileSlotItem | null = null;

  for (const f of items) {
    if (!f) continue;
    const name = f.name.toLowerCase();

    const isLR = name.includes('ont') || name.includes('nanopore') || name.includes('pacbio') || name.includes('hifi') || name.includes('long') || name.includes('.lr.') || name.includes('_lr');
    const isR1 = name.includes('_r1') || name.includes('.r1.') || name.includes('_1.') || name.includes('.1.') ||
      name.endsWith('_1.fq.gz') || name.endsWith('_1.fastq.gz') || name.endsWith('_1.fq') || name.endsWith('_1.fastq') ||
      name.includes('read1') || name.includes('forward');
    const isR2 = name.includes('_r2') || name.includes('.r2.') || name.includes('_2.') || name.includes('.2.') ||
      name.endsWith('_2.fq.gz') || name.endsWith('_2.fastq.gz') || name.endsWith('_2.fq') || name.endsWith('_2.fastq') ||
      name.includes('read2') || name.includes('reverse');

    if (isLR && !foundLR) {
      foundLR = f;
    } else if (isR1 && !foundR1) {
      foundR1 = f;
    } else if (isR2 && !foundR2) {
      foundR2 = f;
    }
  }

  const unassigned = items.filter(it => it !== foundR1 && it !== foundR2 && it !== foundLR);

  if (foundLR || tech.value === 'HYBRID' || items.length >= 3) {
    // 激活混合组装模式
    longReadsFile.value = foundLR || (unassigned.length > 0 && !foundR2 ? (unassigned.pop() ?? null) : null);
    r1File.value = foundR1 || unassigned.shift() || null;
    r2File.value = foundR2 || unassigned.shift() || null;

    tech.value = 'HYBRID';
    mode.value = 'hybrid';
  } else {
    // 常规双端分配
    if (foundR1) {
      r1File.value = foundR1;
    } else if (items[0]) {
      r1File.value = items[0];
    }

    if (foundR2) {
      r2File.value = foundR2;
    } else if (items.length > 1 && !foundR1 && items[1]) {
      r2File.value = items[1];
    }
  }

  // 自动更新任务名与识别类型
  const repFile = r1File.value || longReadsFile.value;
  if (repFile) {
    const cleanName = extractCleanSampleName(repFile.name);
    taskName.value = `${cleanName}_asm`;

    const { detectedTech, detectedSampleType, detectedMode } = inferTechAndType(
      items.map(f => ({ name: f.name })),
      r1File.value?.name || '',
      r2File.value?.name,
      longReadsFile.value?.name
    );
    tech.value = detectedTech;
    sampleType.value = detectedSampleType;
    mode.value = detectedMode;

    const techLabel = detectedTech === 'HYBRID'
      ? '二代+三代混合组装 (Hybrid Assembly)'
      : (detectedTech === 'ILLUMINA'
        ? '二代短读长双端 (Illumina / MGI NGS)'
        : (detectedTech === 'NANOPORE' ? '三代长读长 (Nanopore ONT)' : '三代 PacBio HiFi'));
    autoDetectedSummary.value = `已自动识别：${techLabel} · 样本名: ${cleanName} · 类型: ${detectedSampleType}`;
  }
}

function clearR1() {
  r1File.value = null;
  if (!r2File.value && !longReadsFile.value) autoDetectedSummary.value = null;
}
function clearR2() {
  r2File.value = null;
}
function clearLongReads() {
  longReadsFile.value = null;
}

function onTechChange() {
  if (tech.value === 'HYBRID') {
    mode.value = 'hybrid';
  } else if (mode.value === 'hybrid') {
    mode.value = 'isolate';
  }
}

function onSampleTypeChange() {
  if (isSpades.value) {
    if (sampleType.value === 'METAGENOME') {
      spadesMode.value = 'meta';
    } else if (spadesMode.value === 'meta') {
      spadesMode.value = 'isolate';
    }
  }
}

function onModeChange() {
  if (mode.value === 'hybrid') {
    tech.value = 'HYBRID';
  }
}

function formatBytes(bytes?: number): string {
  if (!bytes) return '';
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return `${(bytes / Math.pow(k, i)).toFixed(1)} ${sizes[i]}`;
}

function resetForm() {
  r1File.value = null;
  r2File.value = null;
  longReadsFile.value = null;
  hostFastaFile.value = null;
  enableHostFilter.value = false;
  scaffoldGaps.value = false;
  enablePolypolish.value = false;
  metaConsensus.value = false;
  enableDepthDownsample.value = false;
  targetDepth.value = 300;
  estimatedGenomeBp.value = 50000;
  enablePhagePostprocess.value = true;
  autoDetectedSummary.value = null;
  taskName.value = `Assembly_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}`;
  isSubmitting.value = false;
}

async function pickHostFasta() {
  if (window.electronAPI) {
    try {
      const bridge = getBridge();
      const paths = await bridge.request_file_load(['fasta', 'fa', 'fna'], false);
      if (paths && paths.length > 0 && paths[0]) {
        const p = paths[0];
        const name = p.split(/[/\\]/).pop() || p;
        hostFastaFile.value = { name, path: p, size: 0 };
        enableHostFilter.value = true;
        return;
      }
    } catch (e) {
      logger.warn('选择宿主 FASTA 失败:', e);
    }
  }
  document.getElementById('assembly-host-fasta-input')?.click();
}

async function handleHostFastaSelect(e: Event) {
  const target = e.target as HTMLInputElement;
  if (!target?.files?.[0]) return;
  const resolved = await resolveFileItem(target.files[0]);
  hostFastaFile.value = resolved;
  enableHostFilter.value = true;
  target.value = '';
}

function clearHostFasta() {
  hostFastaFile.value = null;
  enableHostFilter.value = false;
}

defineExpose({
  resetForm
});

async function onStartAssembly() {
  if (!canSubmit.value || isSubmitting.value) return;
  // 短读长模式需 r1File，混合模式需 r1File 与 longReadsFile
  if (!r1File.value && !longReadsFile.value) return;
  isSubmitting.value = true;

  const params: AssemblyRunParams = {
    name: taskName.value.trim(),
    engine: engine.value,
    sample_type: sampleType.value,
    tech: tech.value,
    mode: mode.value,
    spades_mode: spadesMode.value,
    spades_frugal: isSpades.value ? spadesFrugal.value : false,
    spades_k_list: isSpades.value ? (spadesKList.value.trim() || 'auto') : undefined,
    spades_memory_gb: isSpades.value ? spadesMemoryGb.value : undefined,
    spades_cov_cutoff: isSpades.value ? spadesCovCutoff.value : undefined,
    spades_only_assembler: isSpades.value ? spadesOnlyAssembler.value : false,
    spades_use_scaffolds: isSpades.value ? spadesUseScaffolds.value : true,
    spades_long_read_type: isSpades.value && tech.value === 'HYBRID' ? spadesLongReadType.value : 'auto',
    r1_path: r1File.value ? r1File.value.path : (longReadsFile.value?.path || ''),
    r2_path: r2File.value ? r2File.value.path : undefined,
    r1_name: r1File.value ? r1File.value.name : (longReadsFile.value?.name || ''),
    r2_name: r2File.value ? r2File.value.name : undefined,
    long_reads_path: longReadsFile.value ? longReadsFile.value.path : undefined,
    long_reads_name: longReadsFile.value ? longReadsFile.value.name : undefined,
    threads: threads.value,
    min_contig_length: minContigLength.value,
    min_read_length: minReadLength.value,
    min_containment_identity: minContainmentIdentity.value ?? undefined,
    max_reads: maxReads.value || undefined,
    enable_qc: enableQC.value,
    scaffold_gaps: !isSpades.value && tech.value === 'ILLUMINA' ? scaffoldGaps.value : false,
    enable_polypolish: !isSpades.value && tech.value === 'ILLUMINA' ? enablePolypolish.value : false,
    meta_consensus: (
      !isSpades.value &&
      tech.value === 'ILLUMINA' &&
      (mode.value === 'metagenome' || mode.value === 'metagenome_deep' || mode.value === 'unconstrained')
    ) ? metaConsensus.value : false,
    enable_host_filter: enableHostFilter.value && Boolean(hostFastaFile.value?.path),
    host_fasta: hostFastaFile.value?.path || undefined,
    host_fasta_name: hostFastaFile.value?.name || undefined,
    enable_depth_downsample: enableDepthDownsample.value,
    target_depth: targetDepth.value,
    estimated_genome_bp: estimatedGenomeBp.value,
    enable_phage_postprocess: (sampleType.value === 'PHAGE' || sampleType.value === 'VIRUS') ? enablePhagePostprocess.value : false
  };

  try {
    emit('run', params);
  } finally {
    setTimeout(() => {
      isSubmitting.value = false;
    }, 1500);
  }
}
</script>

<template>
  <div class="assembly-setup-container">
    <!-- 顶部标题 -->
    <div class="setup-header">
      <div class="title-row">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2.2" aria-hidden="true">
          <path d="M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5" />
        </svg>
        <span class="main-title">{{ t('assembly.setup.title') }} ({{ isSpades ? 'SPAdes' : 'NGCS' }})</span>
      </div>
      <p class="sub-title">{{ t('assembly.setup.subtitle') }}</p>
    </div>

    <!-- 拼接引擎选择 (语义化 fieldset + radio 双卡片，符合表单单选规范) -->
    <fieldset class="engine-fieldset">
      <legend class="engine-legend">{{ t('assembly.setup.engine') }}</legend>
      <div class="engine-cards-row">
        <label
          v-for="opt in engineOptions"
          :key="opt.id"
          :for="`assembly-engine-${opt.id}`"
          class="engine-card"
          :class="{ 'is-selected': engine === opt.id, 'is-not-ready': !opt.ready }"
        >
          <input
            :id="`assembly-engine-${opt.id}`"
            v-model="engine"
            type="radio"
            name="assembly-engine"
            :value="opt.id"
            :data-testid="`engine-radio-${opt.id}`"
            class="engine-radio-input"
          />
          <div class="engine-card-content">
            <div class="engine-card-top">
              <span class="engine-card-name">{{ opt.name }}</span>
              <span class="engine-ver-badge" :class="opt.ready ? 'is-ready' : 'is-warn'">
                <template v-if="opt.id === 'spades'">
                  {{ opt.ready ? (opt.version ? `v${opt.version} 就绪` : '已就绪') : (opt.installed ? '需修复运行库' : '未安装') }}
                </template>
                <template v-else>
                  {{ opt.version ? `${opt.version} 内置` : '内置' }}
                </template>
              </span>
            </div>
            <span class="engine-card-desc">{{ opt.description }}</span>
          </div>
        </label>
      </div>

      <!-- SPAdes 未就绪或旧版提示 -->
      <BioAlertBanner
        v-if="isSpades && spadesEngineInfo && !spadesEngineInfo.ready"
        tone="warning"
        compact
        :message="spadesEngineInfo.hint || (spadesEngineInfo.installed ? 'SPAdes 已安装但运行库探针未通过，请先修复后使用。' : 'SPAdes 尚未安装，无法提交任务。')"
      >
        <template #actions>
          <button type="button" class="engine-link-btn" @click="goToSpadesUpdater">
            {{ spadesEngineInfo.installed ? '前往「软件更新」修复 SPAdes' : '前往「软件更新」安装 SPAdes' }}
          </button>
        </template>
      </BioAlertBanner>
      <BioAlertBanner
        v-else-if="isSpades && spadesEngineInfo && spadesEngineInfo.ready && !spadesEngineInfo.supports_frugal"
        tone="info"
        compact
        :message="`当前检测为 SPAdes v${spadesEngineInfo.version}，升级至 v4.3.0+ 可启用 --frugal 省内存模式与新版错误码诊断。`"
      >
        <template #actions>
          <button type="button" class="engine-link-btn" @click="goToSpadesUpdater">
            前往升级
          </button>
        </template>
      </BioAlertBanner>
    </fieldset>

    <!-- 上传区域 -->
    <div class="upload-dropzone" :class="{ 'is-dragging': isDragging, 'has-files': r1File || longReadsFile }"
      @dragover.prevent="isDragging = true" @dragleave.prevent="isDragging = false" @drop.prevent="handleFileDrop">
      <input id="assembly-file-input" type="file" multiple accept=".fastq,.fq,.gz,.fasta,.fa,.fna,.zip"
        class="hidden-file-input" @change="handleFileSelect" />

      <!-- 未选择文件时的空状态 -->
      <div v-if="!r1File && !longReadsFile" class="dropzone-empty" @click="handleDropzoneClick">
        <div class="icon-circle">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="17 8 12 3 7 8" />
            <line x1="12" y1="3" x2="12" y2="15" />
          </svg>
        </div>
        <p class="primary-hint">{{ t('assembly.setup.drop_prefix') }} <span class="click-link">{{
          t('assembly.setup.drop_link') }}</span></p>
        <p class="secondary-hint">{{ t('assembly.setup.drop_desc') }}</p>
      </div>

      <!-- 已选择文件时的卡片展示 -->
      <div v-else class="dropzone-filled">
        <div class="file-slots-row">
          <!-- 槽位 1: R1 卡片 -->
          <div class="file-slot-card" :class="{ 'is-empty-slot': !r1File }">
            <div class="slot-badge r1-badge">
              {{ tech === 'HYBRID' ? '短读长 R1 (正向端)' : (tech === 'ILLUMINA' ? 'Read 1 (正向端 / Forward)' : '长读长数据 (Long Reads)') }}
            </div>
            <div v-if="r1File" class="slot-info">
              <span class="file-name" :title="r1File.path">{{ r1File.name }}</span>
              <span class="file-size">{{ formatBytes(r1File.size) }}</span>
            </div>
            <div v-else class="slot-empty-hint" @click.stop="openSlotPicker('r1')">
              <span>+ 选择或拖入 {{ tech === 'HYBRID' ? '短读长 R1 文件' : '测序文件' }}</span>
            </div>
            <button type="button" v-if="r1File" class="remove-btn" @click.stop="clearR1" title="移除该文件">×</button>
          </div>

          <!-- 槽位 2: R2 卡片 (在 ILLUMINA 或 HYBRID 模式下显示) -->
          <div v-if="tech === 'ILLUMINA' || tech === 'HYBRID'" class="file-slot-card"
            :class="{ 'is-empty-slot': !r2File }">
            <div class="slot-badge r2-badge">
              {{ tech === 'HYBRID' ? '短读长 R2 (反向端)' : 'Read 2 (反向端 / Reverse)' }}
            </div>
            <div v-if="r2File" class="slot-info">
              <span class="file-name" :title="r2File.path">{{ r2File.name }}</span>
              <span class="file-size">{{ formatBytes(r2File.size) }}</span>
            </div>
            <div v-else class="slot-empty-hint" @click.stop="openSlotPicker('r2')">
              <span>+ 选择或拖入 R2 双端文件</span>
            </div>
            <button type="button" v-if="r2File" class="remove-btn" @click.stop="clearR2" title="移除该文件">×</button>
          </div>

          <!-- 槽位 3: 长读长卡片 (在 HYBRID 模式下显示) -->
          <div v-if="tech === 'HYBRID'" class="file-slot-card" :class="{ 'is-empty-slot': !longReadsFile }">
            <div class="slot-badge lr-badge">三代长读长 (Nanopore / PacBio)</div>
            <div v-if="longReadsFile" class="slot-info">
              <span class="file-name" :title="longReadsFile.path">{{ longReadsFile.name }}</span>
              <span class="file-size">{{ formatBytes(longReadsFile.size) }}</span>
            </div>
            <div v-else class="slot-empty-hint" @click.stop="openSlotPicker('lr')">
              <span>+ 选择或拖入三代长读长文件</span>
            </div>
            <button type="button" v-if="longReadsFile" class="remove-btn" @click.stop="clearLongReads"
              title="移除该文件">×</button>
          </div>
        </div>

        <!-- 智能识别提示徽章 -->
        <div v-if="autoDetectedSummary" class="auto-detected-banner">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2.5">
            <polyline points="20 6 9 17 4 12" />
          </svg>
          <span>{{ autoDetectedSummary }}</span>
        </div>

        <div class="replace-actions">
          <button type="button" class="text-btn" @click="handleDropzoneClick">
            {{ t('assembly.setup.reselect') }}
          </button>
        </div>
      </div>
    </div>

    <!-- 基础参数配置表单 -->
    <div class="form-grid">
      <!-- 任务名称 -->
      <div class="form-group">
        <label class="form-label">{{ t('assembly.setup.task_name') }}</label>
        <input v-model="taskName" type="text" class="form-input"
          :placeholder="t('assembly.setup.task_name_placeholder')" />
      </div>

      <!-- 测序平台 -->
      <div class="form-group">
        <label class="form-label">{{ t('assembly.setup.tech') }}</label>
        <select v-model="tech" class="form-select" @change="onTechChange">
          <option value="ILLUMINA">二代短读长双端 (Illumina / MGI NGS)</option>
          <option value="NANOPORE">三代长读长 (Oxford Nanopore ONT)</option>
          <option value="PACBIO_HIFI">三代高精度长读长 (PacBio HiFi)</option>
          <option value="HYBRID">二代+三代混合组装 (Illumina + Nanopore/PacBio)</option>
        </select>
      </div>

      <!-- 样本生物类型 -->
      <div class="form-group">
        <label class="form-label" for="assembly-sample-type">{{ t('assembly.setup.sample_type') }}</label>
        <select id="assembly-sample-type" v-model="sampleType" class="form-select" @change="onSampleTypeChange">
          <option value="BACTERIA">细菌 (Bacteria / Archaea)</option>
          <option value="PHAGE">噬菌体 (Bacteriophage)</option>
          <option value="VIRUS">病毒 (Virus)</option>
          <option value="METAGENOME">宏基因组 (Metagenome)</option>
        </select>
      </div>

      <!-- 组装模式：按引擎切换 NGCS / SPAdes -->
      <div v-if="!isSpades" class="form-group">
        <label class="form-label" for="assembly-ngcs-mode">{{ t('assembly.setup.mode') }}</label>
        <select id="assembly-ngcs-mode" v-model="mode" class="form-select" @change="onModeChange">
          <option value="isolate">单菌分离株模式 (Isolate - 高深度单菌精修)</option>
          <option value="metagenome">宏基因组模式 (Metagenome - 复杂多丰度群落)</option>
          <option value="metagenome_deep">宏基因组深度模式 (Metagenome Deep - 超低丰度深度挖掘)</option>
          <option value="unconstrained">无约束模式 (Unconstrained - 极端复杂/微小环状结构)</option>
          <option value="hybrid">混合拼接模式 (Hybrid - 短读长Unitig + 长读长物理跨越)</option>
        </select>
      </div>

      <div v-else class="form-group">
        <label class="form-label" for="assembly-spades-mode">{{ t('assembly.setup.spades_mode') }}</label>
        <select
          id="assembly-spades-mode"
          v-model="spadesMode"
          class="form-select"
          data-testid="spades-mode-select"
        >
          <option value="isolate">单菌分离株 (--isolate - 高覆盖单菌/噬菌体推荐)</option>
          <option value="careful">精细纠错 (--careful - 降低错配与短 Indel)</option>
          <option value="meta">宏基因组 (--meta - metaSPAdes 双端群落)</option>
          <option value="plasmid">质粒提取 (--plasmid - plasmidSPAdes)</option>
          <option value="metaplasmid">宏基因组质粒 (--metaplasmid)</option>
          <option value="metaviral">宏基因组病毒 (--metaviral - 病毒/噬菌体挖掘)</option>
          <option value="rnaviral">RNA 病毒 (--rnaviral)</option>
          <option value="default">标准默认模式 (含 BayesHammer 纠错)</option>
        </select>
      </div>

      <!-- 线程数 -->
      <div class="form-group">
        <label class="form-label" for="assembly-threads">{{ t('assembly.setup.threads') }}</label>
        <input id="assembly-threads" v-model.number="threads" type="number" min="1" max="64" class="form-input" />
      </div>
    </div>

    <!-- SPAdes 不支持纯三代长读拦截提示 -->
    <BioAlertBanner
      v-if="isSpadesUnsupportedTech"
      data-testid="spades-unsupported-tech-banner"
      tone="warning"
      compact
      message="SPAdes 仅支持二代短读长及二代+三代混合组装，不支持纯三代长读长单独拼接。"
    >
      <template #actions>
        <div class="notice-actions">
          <button type="button" class="engine-link-btn" @click="engine = 'ngcs'">
            切换回 NGCS 引擎
          </button>
          <button type="button" class="engine-link-btn" @click="tech = 'HYBRID'">
            改为混合组装
          </button>
        </div>
      </template>
    </BioAlertBanner>

    <!-- 高级调优参数折叠面板 (随引擎切换 NGCS / SPAdes) -->
    <div class="advanced-panel-wrapper">
      <div class="advanced-toggle" @click="showAdvanced = !showAdvanced">
        <div class="adv-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <circle cx="12" cy="12" r="3" />
            <path
              d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
          </svg>
          <span class="adv-title">{{ isSpades ? t('assembly.setup.spades_advanced_title') : t('assembly.setup.advanced_title') }}</span>
        </div>
        <span class="adv-arrow" :class="{ 'is-open': showAdvanced }">▼</span>
      </div>

      <!-- NGCS 高级参数 -->
      <div v-show="showAdvanced && !isSpades" class="advanced-form-grid">
        <!-- 最小 Contig 长度 -->
        <div class="form-group">
          <label class="form-label">{{ t('assembly.setup.min_contig') }}</label>
          <input v-model.number="minContigLength" type="number" min="100" step="100" class="form-input"
            placeholder="默认: 500" />
          <span class="field-hint">过滤短于此长度的碎片 (--min-contig-len)</span>
        </div>

        <!-- 气泡去重相似度阈值 -->
        <div class="form-group">
          <label class="form-label">气泡冗余去重相似度阈值 (可选)</label>
          <input v-model.number="minContainmentIdentity" type="number" min="0.5" max="1.0" step="0.01"
            class="form-input" placeholder="默认留空: 自动适配 (ONT 0.85, 二代 0.92~0.98)" />
          <span class="field-hint">留空时使用默认过滤阈值 (--min-containment-identity)</span>
        </div>

        <!-- 长读长最小长度过滤 -->
        <div v-if="tech !== 'ILLUMINA'" class="form-group">
          <label class="form-label">长读长过滤最小长度 (bp)</label>
          <input v-model.number="minReadLength" type="number" min="200" step="100" class="form-input"
            placeholder="默认: 1000" />
          <span class="field-hint">过滤超短读长 (--min-len)</span>
        </div>

        <!-- 最大读取 Reads 上限 -->
        <div class="form-group">
          <label class="form-label">最大读取 Reads 数量 (可选)</label>
          <input v-model.number="maxReads" type="number" min="10000" step="50000" class="form-input"
            placeholder="默认留空 (使用全量测序数据)" />
          <span class="field-hint">留空为全量分析；填数值将截断 Reads 以供快速测试 (--max-reads)</span>
        </div>

        <!-- Fastp 质控开关 -->
        <div class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="enableQC" type="checkbox" class="form-checkbox" />
            <span>{{ t('assembly.setup.enable_qc') }}</span>
          </label>
          <span class="field-hint">如已在上游完成严格质控可取消勾选以提升速度</span>
        </div>

        <!-- 双端短读间隙脚手架开关 -->
        <div v-if="tech === 'ILLUMINA'" class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="scaffoldGaps" type="checkbox" class="form-checkbox" data-testid="toggle-scaffold-gaps" />
            <span>启用双端间隙连接（输出含 N 支架）</span>
          </label>
          <span class="field-hint">利用唯一双端配对连接无法跨过长重复的片段并插入估算长度的 N，同时保留无 N 原始片段</span>
        </div>

        <!-- 短读多映射精细抛光开关 -->
        <div v-if="tech === 'ILLUMINA'" class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="enablePolypolish" type="checkbox" class="form-checkbox" data-testid="toggle-polypolish" />
            <span>启用短读精细抛光（需 minimap2）</span>
          </label>
          <span class="field-hint">回贴短读修正重复区与短插入缺失（耗时明显增加；未安装 minimap2 时自动跳过）</span>
        </div>

        <!-- 宏基因组保守气泡合并开关 -->
        <div v-if="tech === 'ILLUMINA' && (mode === 'metagenome' || mode === 'metagenome_deep' || mode === 'unconstrained')"
          class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="metaConsensus" type="checkbox" class="form-checkbox" data-testid="toggle-meta-consensus" />
            <span>宏基因组保守气泡合并（输出变异图）</span>
          </label>
          <span class="field-hint">合并极高相似的单点微气泡以提升片段连续度，同时保留结构差异并导出 strain_variants.gfa；默认关闭以独立保留相近菌株</span>
        </div>
      </div>

      <!-- SPAdes 4.3 高级参数 -->
      <div v-show="showAdvanced && isSpades" class="advanced-form-grid">
        <div class="form-group">
          <label class="form-label" for="spades-min-contig">{{ t('assembly.setup.min_contig') }}</label>
          <input id="spades-min-contig" v-model.number="minContigLength" type="number" min="100" step="100" class="form-input"
            placeholder="默认: 500" />
          <span class="field-hint">过滤短于此长度的碎片，原始完整产物同步归档保留</span>
        </div>

        <div class="form-group">
          <label class="form-label" for="spades-klist">K-mer 阶梯列表 (-k)</label>
          <input
            id="spades-klist"
            v-model="spadesKList"
            type="text"
            class="form-input"
            data-testid="input-spades-klist"
            placeholder="auto（或 21,33,55,77）"
            autocorrect="off"
            autocapitalize="none"
            spellcheck="false"
          />
          <span class="field-hint">填 auto 自动推断，或填 15–127 之间逗号分隔的奇数</span>
        </div>

        <div class="form-group">
          <label class="form-label" for="spades-mem-gb">内存上限 (-m, GB)</label>
          <input id="spades-mem-gb" v-model.number="spadesMemoryGb" type="number" min="2" max="512" step="2" class="form-input" />
          <span class="field-hint">超出内存上限时 SPAdes 4.3 返回错误码 68 以便快速定位</span>
        </div>

        <div class="form-group">
          <label class="form-label" for="spades-cov-cutoff">覆盖度截断 (--cov-cutoff)</label>
          <select
            id="spades-cov-cutoff"
            v-model="spadesCovCutoff"
            class="form-select"
            :disabled="isSpadesMetaFamily"
          >
            <option value="off">关闭 (off - 默认)</option>
            <option value="auto">自动估算 (auto)</option>
            <option value="2">2x</option>
            <option value="5">5x</option>
            <option value="10">10x</option>
          </select>
          <span class="field-hint">
            {{ isSpadesMetaFamily ? '宏基因组/病毒模式下 SPAdes 不支持 --cov-cutoff' : '剔除极低覆盖噪声边' }}
          </span>
        </div>

        <div v-if="tech === 'HYBRID'" class="form-group">
          <label class="form-label" for="spades-lr-type">混合三代长读类型</label>
          <select id="spades-lr-type" v-model="spadesLongReadType" class="form-select">
            <option value="auto">自动识别文件名 (PacBio / Nanopore)</option>
            <option value="nanopore">Oxford Nanopore (--nanopore)</option>
            <option value="pacbio">PacBio (--pacbio)</option>
          </select>
          <span class="field-hint">指定混合拼接传入 SPAdes 的长读长参数类型</span>
        </div>

        <div class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="enableQC" type="checkbox" class="form-checkbox" />
            <span>{{ t('assembly.setup.enable_qc') }}</span>
          </label>
          <span class="field-hint">拼接前先执行 Fastp 去接头与低质量修剪</span>
        </div>

        <div class="form-group checkbox-group">
          <label class="checkbox-label">
            <input
              v-model="spadesFrugal"
              type="checkbox"
              class="form-checkbox"
              data-testid="toggle-spades-frugal"
            />
            <span>启用省内存模式 (--frugal, SPAdes 4.3+)</span>
          </label>
          <span class="field-hint">显著降低高菌株变异复杂宏基因组内存占用，可能轻微影响连续性</span>
        </div>

        <div class="form-group checkbox-group">
          <label class="checkbox-label">
            <input
              v-model="spadesOnlyAssembler"
              type="checkbox"
              class="form-checkbox"
              :disabled="spadesMode === 'isolate'"
            />
            <span>仅执行拼接，跳过读段纠错 (--only-assembler)</span>
          </label>
          <span class="field-hint">isolate 模式默认跳过纠错；上游已完成纠错时可勾选提速</span>
        </div>

        <div class="form-group checkbox-group">
          <label class="checkbox-label">
            <input v-model="spadesUseScaffolds" type="checkbox" class="form-checkbox" />
            <span>主结果优先采用 Scaffolds 支架序列</span>
          </label>
          <span class="field-hint">关闭时以无 N 的 contigs.fasta 作为主输出，两份文件均同步保留</span>
        </div>
      </div>
    </div>

    <!-- 噬菌体专项前后处理面板 -->
    <div v-if="sampleType === 'PHAGE' || sampleType === 'VIRUS' || showAdvanced" class="phage-refinement-panel"
      data-testid="phage-refinement-setup">
      <div class="phage-panel-head">
        <strong>噬菌体专项前后处理</strong>
        <span class="phage-panel-sub">可选宿主过滤、超高深度下采样与组装后包装/环化/起点旋转精修</span>
      </div>
      <div class="phage-panel-grid">
        <div class="form-group phage-panel-item">
          <label class="checkbox-label">
            <input v-model="enableHostFilter" type="checkbox" class="form-checkbox" />
            <span>去宿主污染过滤 (需指定宿主参考 FASTA)</span>
          </label>
          <div class="host-picker-row">
            <input id="assembly-host-fasta-input" type="file" accept=".fasta,.fa,.fna" class="hidden-file-input"
              @change="handleHostFastaSelect" />
            <button type="button" class="host-pick-btn" :title="hostFastaFile?.name" @click="pickHostFasta">
              {{ hostFastaFile ? `已选: ${hostFastaFile.name}` : '选择宿主 FASTA' }}
            </button>
            <button v-if="hostFastaFile" type="button" class="host-clear-btn" @click="clearHostFasta">
              清除
            </button>
          </div>
        </div>

        <div class="form-group phage-panel-item">
          <label class="checkbox-label">
            <input v-model="enableDepthDownsample" type="checkbox" class="form-checkbox" />
            <span>超高深度自动同步下采样</span>
          </label>
          <div class="downsample-inputs">
            <label class="ds-field" title="目标深度 (x)">
              <input v-model.number="targetDepth" type="number" min="50" step="50" class="form-input ds-input"
                aria-label="目标深度 (x)" :disabled="!enableDepthDownsample" />
              <span class="ds-unit">x</span>
            </label>
            <span class="ds-sep" aria-hidden="true">/</span>
            <label class="ds-field ds-field-len" title="估算噬菌体基因组长度 (bp)">
              <span class="ds-unit">估长</span>
              <input v-model.number="estimatedGenomeBp" type="number" min="5000" step="5000" class="form-input ds-input"
                aria-label="估算噬菌体基因组长度 (bp)" :disabled="!enableDepthDownsample" />
              <span class="ds-unit">bp</span>
            </label>
          </div>
        </div>

        <div v-if="sampleType === 'PHAGE' || sampleType === 'VIRUS'" class="form-group phage-panel-item">
          <label class="checkbox-label">
            <input v-model="enablePhagePostprocess" type="checkbox" class="form-checkbox" />
            <span>组装后精修 (包装推断 / 跨接环化校验 / TerL 起点旋转)</span>
          </label>
          <span class="field-hint phage-hint">产出独立标准化序列 assembly_phage_standardized.fasta，不改写原始输出</span>
        </div>
      </div>
    </div>

    <!-- 底部操作按钮 -->
    <div class="setup-footer">
      <div class="status-tip">
        <span v-if="isBusy" class="busy-pill">
          <span class="busy-dot"></span>
          {{ t('assembly.setup.busy_hint') }}
        </span>
      </div>

      <button type="button" class="submit-btn" :class="{ 'is-busy-mode': isBusy }"
        :disabled="!canSubmit || isSubmitting" @click="onStartAssembly">
        <svg v-if="isSubmitting" class="spin-icon" width="16" height="16" viewBox="0 0 24 24" fill="none"
          stroke="currentColor" stroke-width="2.5">
          <circle cx="12" cy="12" r="10" stroke-dasharray="32" stroke-dashoffset="12" />
        </svg>
        <svg v-else width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
          <polygon points="5 3 19 12 5 21 5 3" />
        </svg>
        <span>{{ isSubmitting ? '正在启动...' : (isBusy ? '加入组装排队队列' : '启动基因组拼接') }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.assembly-setup-container {
  display: flex;
  flex-direction: column;
  gap: 20px;
  width: 100%;
}

.setup-header .title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.main-title {
  font-size: 1.15rem;
  font-weight: 700;
  color: #0f172a;
}

.sub-title {
  font-size: 0.8rem;
  color: #64748b;
  margin-top: 4px;
}

.upload-dropzone {
  border: 2px dashed #cbd5e1;
  border-radius: 12px;
  background: #f8fafc;
  padding: 20px;
  text-align: center;
  transition: all 0.2s ease;
  cursor: pointer;
}

.upload-dropzone:hover,
.upload-dropzone.is-dragging {
  border-color: #3b82f6;
  background: #eff6ff;
}

.upload-dropzone.has-files {
  cursor: default;
  padding: 16px;
  border-style: solid;
  border-color: #e2e8f0;
  background: #ffffff;
}

.hidden-file-input {
  display: none;
}

.dropzone-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.icon-circle {
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: #eff6ff;
  display: flex;
  align-items: center;
  justify-content: center;
}

.primary-hint {
  font-size: 0.9rem;
  font-weight: 600;
  color: #1e293b;
}

.click-link {
  color: #2563eb;
  text-decoration: underline;
}

.secondary-hint {
  font-size: 0.75rem;
  color: #94a3b8;
}

.dropzone-filled {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.file-slots-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}

.file-slot-card {
  position: relative;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  text-align: left;
}

.file-slot-card.is-empty-slot {
  border-style: dashed;
  cursor: pointer;
  background: transparent;
}

.slot-badge {
  font-size: 0.65rem;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 3px;
  align-self: flex-start;
}

.r1-badge {
  background: #dbeafe;
  color: #1e40af;
}

.r2-badge {
  background: #e0e7ff;
  color: #3730a3;
}

.lr-badge {
  background: #f3e8ff;
  color: #7e22ce;
}

.slot-info {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.file-name {
  font-size: 0.8rem;
  font-weight: 600;
  color: #1e293b;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-size {
  font-size: 0.7rem;
  color: #64748b;
  white-space: nowrap;
}

.slot-empty-hint {
  font-size: 0.75rem;
  color: #94a3b8;
  padding: 6px 0;
}

.remove-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  background: none;
  border: none;
  font-size: 1.1rem;
  color: #94a3b8;
  cursor: pointer;
  line-height: 1;
}

.remove-btn:hover {
  color: #ef4444;
}

.auto-detected-banner {
  background: #eff6ff;
  border: 1px solid #dbeafe;
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 0.75rem;
  color: #1d4ed8;
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
}

.replace-actions {
  display: flex;
  justify-content: flex-end;
}

.text-btn {
  background: none;
  border: none;
  font-size: 0.75rem;
  color: #2563eb;
  cursor: pointer;
}

.text-btn:hover {
  text-decoration: underline;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 20px;
}

.form-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.form-label {
  font-size: 0.78rem;
  font-weight: 600;
  color: #475569;
}

.form-input,
.form-select {
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
  height: 38px;
  padding: 0 12px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-size: 0.85rem;
  color: #1e293b;
  background: #ffffff;
  outline: none;
  transition: border-color 0.2s;
}

.form-input:focus,
.form-select:focus {
  border-color: #2563eb;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.1);
}

.advanced-panel-wrapper {
  background: white;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  overflow: hidden;
}

.advanced-toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 18px;
  cursor: pointer;
  background: #f8fafc;
  user-select: none;
  transition: background 0.2s;
}

.advanced-toggle:hover {
  background: #f1f5f9;
}

.adv-left {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #334155;
}

.adv-title {
  font-size: 0.82rem;
  font-weight: 600;
}

.adv-arrow {
  font-size: 0.75rem;
  color: #94a3b8;
  transition: transform 0.2s;
}

.adv-arrow.is-open {
  transform: rotate(180deg);
}

.advanced-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
  padding: 18px;
  border-top: 1px solid #f1f5f9;
}

.field-hint {
  font-size: 0.68rem;
  color: #94a3b8;
}

.checkbox-group {
  justify-content: center;
}

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.8rem;
  font-weight: 600;
  color: #334155;
  cursor: pointer;
}

.form-checkbox {
  width: 16px;
  height: 16px;
  accent-color: #2563eb;
  cursor: pointer;
}

.setup-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 10px;
  padding-bottom: 28px;
  width: 100%;
}

.busy-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.75rem;
  color: #b45309;
  background: #fef3c7;
  padding: 4px 10px;
  border-radius: 20px;
}

.busy-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #d97706;
  animation: pulse 1.5s infinite;
}

.submit-btn {
  height: 44px;
  padding: 0 28px;
  border-radius: 8px;
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: white;
  border: none;
  font-size: 0.9rem;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 8px;
  box-shadow: 0 4px 12px rgba(37, 99, 235, 0.25);
  transition: all 0.2s;
}

.submit-btn:hover:not(:disabled) {
  background: linear-gradient(135deg, #1d4ed8, #1e40af);
  transform: translateY(-1px);
  box-shadow: 0 6px 16px rgba(37, 99, 235, 0.35);
}

.submit-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
  box-shadow: none;
}

.spin-icon {
  animation: spin 1s linear infinite;
}

.phage-refinement-panel {
  border: 1px solid #cbd5e1;
  border-radius: 10px;
  background: #f8fafc;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  container-type: inline-size;
}

.phage-panel-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 10px;
  font-size: 0.85rem;
  color: #0f172a;
}

.phage-panel-sub {
  font-size: 0.74rem;
  color: #64748b;
  line-height: 1.4;
}

.phage-panel-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  align-items: start;
  gap: 14px 18px;
}

.phage-panel-item {
  gap: 8px;
  min-width: 0;
}

.phage-panel-item .checkbox-label {
  align-items: flex-start;
  line-height: 1.4;
}

.phage-panel-item .form-checkbox {
  flex: 0 0 auto;
  margin-top: 2px;
}

.host-picker-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.downsample-inputs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
  width: 100%;
}

.ds-field {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: 1 1 84px;
  min-width: 0;
}

.ds-field-len {
  flex: 1.35 1 124px;
}

.ds-input {
  height: 34px;
  padding: 0 8px;
  font-size: 0.82rem;
  font-variant-numeric: tabular-nums;
}

.ds-input:disabled {
  background: #f1f5f9;
  color: #64748b;
  cursor: not-allowed;
}

.ds-sep {
  flex: 0 0 auto;
  font-size: 0.74rem;
  color: #94a3b8;
}

.phage-hint {
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.host-pick-btn {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #1e293b;
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 0.76rem;
  cursor: pointer;
}

.host-clear-btn {
  flex: 0 0 auto;
  border: 1px solid #fecaca;
  background: #fef2f2;
  color: #dc2626;
  border-radius: 6px;
  padding: 6px 8px;
  font-size: 0.74rem;
  cursor: pointer;
}

.ds-unit {
  flex: 0 0 auto;
  font-size: 0.74rem;
  color: #64748b;
  white-space: nowrap;
}

.engine-fieldset {
  margin: 0;
  padding: 14px 18px 16px;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.engine-legend {
  font-size: 0.78rem;
  font-weight: 700;
  color: #475569;
  padding: 0 6px;
}

.engine-cards-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}

.engine-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 14px;
  border: 1.5px solid #e2e8f0;
  border-radius: 10px;
  background: #f8fafc;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s, box-shadow 0.15s;
}

.engine-card:hover {
  border-color: #93c5fd;
  background: #f8fbff;
}

.engine-card.is-selected {
  border-color: #2563eb;
  background: #eff6ff;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.12);
}

.engine-card:has(.engine-radio-input:focus-visible) {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}

.engine-radio-input {
  margin-top: 3px;
  width: 16px;
  height: 16px;
  accent-color: #2563eb;
  flex-shrink: 0;
  cursor: pointer;
}

.engine-card-content {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.engine-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.engine-card-name {
  font-size: 0.9rem;
  font-weight: 700;
  color: #0f172a;
}

.engine-ver-badge {
  font-size: 0.7rem;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  white-space: nowrap;
}

.engine-ver-badge.is-ready {
  background: #dcfce7;
  color: #15803d;
}

.engine-ver-badge.is-warn {
  background: #fef3c7;
  color: #b45309;
}

.engine-card-desc {
  font-size: 0.74rem;
  color: #64748b;
  line-height: 1.4;
}

.engine-notice-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 12px;
  border-radius: 8px;
  font-size: 0.78rem;
}

.engine-notice-bar.is-warn {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
}

.engine-notice-bar.is-info {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e40af;
}

.notice-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.engine-link-btn {
  border: 1px solid currentColor;
  background: #ffffff;
  color: inherit;
  font-size: 0.75rem;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
}

.engine-link-btn:hover {
  background: rgba(255, 255, 255, 0.75);
}
</style>
