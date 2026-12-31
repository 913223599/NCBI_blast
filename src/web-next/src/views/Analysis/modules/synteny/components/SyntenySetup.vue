<script setup lang="ts">
/**
 * SyntenySetup - 基因组共线性多源选样与分析配置面板
 * 复用公共组件 SearchableSampleSelect (displayMode="inline") 展示拼接/注释/菌毒种库历史卡片，严格防溢出。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { BioCard, BioEmptyState, BioTabs, type BioTabItem } from '../../../../../components/ui'
import SearchableSampleSelect, {
  type SampleOption,
  type SampleOptionTag,
} from '../../../../../components/common/SearchableSampleSelect.vue'
import { useLocalFileTransfer } from '../../../../../composables/useLocalFileTransfer'
import { formatLength } from '../../../../../utils/genomeTrackKernel'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'
import type {
  SyntenyAlignMode,
  SyntenyComparisonScope,
  SyntenyGenomeSource,
  SyntenyRunPayload,
  SyntenySourcesResponse,
} from '../types'

const props = defineProps<{
  sources: SyntenySourcesResponse
  isSourcesLoading: boolean
  isSubmitting: boolean
  selectedGenomes: SyntenyGenomeSource[]
  taskName: string
  presetParams?: Partial<SyntenyRunPayload> | null
  presetVersion?: number
  handoffNotice?: string
}>()

const emit = defineEmits<{
  (e: 'update:selectedGenomes', list: SyntenyGenomeSource[]): void
  (e: 'update:taskName', name: string): void
  (e: 'refresh-sources'): void
  (e: 'submit', payload: SyntenyRunPayload): void
}>()

const { openNativeFileDialog, resolveBatchFilePaths } = useLocalFileTransfer()

const activeTab = ref<string>('assembly')
const sourceTabs = computed<BioTabItem[]>(() => [
  { value: 'assembly', label: '拼接任务', count: props.sources.assemblies.length },
  { value: 'annotation', label: '注释任务', count: props.sources.annotations.length },
  { value: 'biobank', label: '菌毒种库', count: props.sources.biobank_samples.length },
  { value: 'file', label: '本地文件' },
])
const localFileInputRef = ref<HTMLInputElement | null>(null)
const draggingIdx = ref<number | null>(null)

// 分析参数（默认采用推荐配置）
const alignMode = ref<SyntenyAlignMode>('auto')
const comparisonScope = ref<SyntenyComparisonScope>('adjacent')
const referenceIndex = ref<number>(0)
const autoOrientAndOrder = ref<boolean>(true)
const autoCircularShift = ref<boolean>(true)
const primaryOnly = ref<boolean>(true)
const predictOrfIfMissing = ref<boolean>(false)
const includeAniMatrix = ref<boolean>(true)
const minIdentity = ref<number>(70)
const minAlignmentLength = ref<number>(300)
const minBlockLength = ref<number>(500)
const minIslandLength = ref<number>(1000)

watch(
  () => props.selectedGenomes.length,
  (len) => {
    if (referenceIndex.value >= len) {
      referenceIndex.value = Math.max(0, len - 1)
    }
  }
)

let applyingPreset = false

watch(
  () => [props.presetVersion, props.presetParams] as const,
  async ([, params]) => {
    if (!params) return
    applyingPreset = true
    if (params.align_mode) alignMode.value = params.align_mode
    if (params.comparison_scope) comparisonScope.value = params.comparison_scope
    if (typeof params.reference_index === 'number') {
      referenceIndex.value = Math.max(0, Math.min(params.reference_index, Math.max(0, props.selectedGenomes.length - 1)))
    }
    if (typeof params.auto_orient_and_order === 'boolean') autoOrientAndOrder.value = params.auto_orient_and_order
    if (typeof params.auto_circular_shift === 'boolean') autoCircularShift.value = params.auto_circular_shift
    if (typeof params.primary_only === 'boolean') primaryOnly.value = params.primary_only
    if (typeof params.predict_orf_if_missing === 'boolean') predictOrfIfMissing.value = params.predict_orf_if_missing
    if (typeof params.include_ani_matrix === 'boolean') includeAniMatrix.value = params.include_ani_matrix
    if (typeof params.min_identity === 'number') minIdentity.value = params.min_identity
    if (typeof params.min_alignment_length === 'number') minAlignmentLength.value = params.min_alignment_length
    if (typeof params.min_block_length === 'number') minBlockLength.value = params.min_block_length
    if (typeof params.min_island_length === 'number') minIslandLength.value = params.min_island_length
    await nextTick()
    applyingPreset = false
  },
  { immediate: true }
)

watch(alignMode, (mode) => {
  if (applyingPreset) return
  if (mode === 'tblastx' || mode === 'protein') {
    if (minIdentity.value >= 65) minIdentity.value = 35
  } else if (mode === 'blastn' || mode === 'hybrid') {
    if (minIdentity.value < 50) minIdentity.value = 70
  }
})

function genomeKey(item: Pick<SyntenyGenomeSource, 'source_kind' | 'source_id' | 'file_path'>): string {
  return `${item.source_kind}:${item.source_id || item.file_path || ''}`
}

const assemblyCategories = [
  { value: 'ALL', label: '全部' },
  { value: 'BACTERIA', label: '细菌' },
  { value: 'PHAGE', label: '噬菌体' },
]

function normalizeBioCategory(raw?: string): string {
  const up = (raw || '').toUpperCase()
  return up.includes('PHAGE') || up.includes('VIRUS') ? 'PHAGE' : 'BACTERIA'
}

const assemblyCardItems = computed<SampleOption[]>(() =>
  props.sources.assemblies.map((a) => {
    const tags: SampleOptionTag[] = [
      { label: a.engine.toUpperCase().includes('SPADES') ? 'SPAdes' : a.engine.toUpperCase(), tone: a.engine.toLowerCase().includes('spades') ? 'purple' : 'slate' },
      { label: a.sample_type || 'BACTERIA', tone: 'blue' },
    ]
    if (a.tech) tags.push({ label: a.tech, tone: 'slate' })
    if (a.is_circular) tags.push({ label: '环状', tone: 'green' })
    if (a.standardized) tags.push({ label: '起点标准化', tone: 'teal' })
    return {
      id: a.task_id,
      name: a.name,
      type: normalizeBioCategory(a.sample_type),
      timestamp: a.created_at,
      tags,
      stats: [
        { label: '总长', value: formatLength(a.total_length) },
        { label: 'Contigs', value: String(a.contigs) },
        { label: 'N50', value: formatLength(a.n50) },
        { label: 'GC', value: `${a.gc_percent}%` },
      ],
      searchText: `${a.sample_id || ''} ${a.engine} ${a.sample_type}`,
    }
  })
)

const annotationCardItems = computed<SampleOption[]>(() =>
  props.sources.annotations.map((a) => ({
    id: a.task_id,
    name: a.task_name,
    type: normalizeBioCategory(a.sample_type),
    timestamp: a.created_at,
    tags: [
      { label: a.sample_type || 'PHAGE', tone: 'blue' },
      { label: `${a.feature_count} CDS`, tone: 'green' },
    ],
    stats: [
      { label: '总长', value: formatLength(a.genome_length) },
      { label: 'CDS', value: String(a.feature_count) },
    ],
  }))
)

const biobankCardItems = computed<SampleOption[]>(() =>
  props.sources.biobank_samples.map((b) => ({
    id: b.sample_id,
    name: b.name,
    type: normalizeBioCategory(b.sample_type),
    tags: [
      { label: b.sample_id, tone: 'slate' },
      { label: b.sample_type || 'BACTERIA', tone: 'blue' },
      { label: `关联 ${b.linked_module}`, tone: 'teal' },
    ],
    subtitle: b.species || '未标注物种',
    searchText: `${b.species} ${b.linked_module}`,
  }))
)

const selectedAssemblyIds = computed(() =>
  props.selectedGenomes.filter((g) => g.source_kind === 'assembly').map((g) => g.source_id)
)
const selectedAnnotationIds = computed(() =>
  props.selectedGenomes.filter((g) => g.source_kind === 'annotation').map((g) => g.source_id)
)
const selectedBiobankIds = computed(() =>
  props.selectedGenomes.filter((g) => g.source_kind === 'biobank').map((g) => g.source_id)
)

function toggleGenome(item: SyntenyGenomeSource): void {
  const list = [...props.selectedGenomes]
  const k = genomeKey(item)
  const idx = list.findIndex((g) => genomeKey(g) === k)
  if (idx >= 0) {
    list.splice(idx, 1)
  } else if (list.length < 20) {
    list.push(item)
  }
  emit('update:selectedGenomes', list)
}

function handleToggleAssembly(card: SampleOption): void {
  const a = props.sources.assemblies.find((item) => item.task_id === card.id)
  if (!a) return
  toggleGenome({
    source_kind: 'assembly',
    source_id: a.task_id,
    label: a.name,
    file_path: a.fasta_path,
    prefer_standardized: true,
    sample_id: a.sample_id || undefined,
    sample_type: a.sample_type || undefined,
  })
}

function handleSelectAllAssemblies(cards: SampleOption[]): void {
  const list = [...props.selectedGenomes]
  const existing = new Set(list.map(genomeKey))
  const byId = new Map(props.sources.assemblies.map((a) => [a.task_id, a]))
  for (const c of cards) {
    if (list.length >= 20) break
    const a = byId.get(c.id)
    if (!a) continue
    const item: SyntenyGenomeSource = {
      source_kind: 'assembly',
      source_id: a.task_id,
      label: a.name,
      file_path: a.fasta_path,
      prefer_standardized: true,
      sample_id: a.sample_id || undefined,
      sample_type: a.sample_type || undefined,
    }
    if (!existing.has(genomeKey(item))) {
      existing.add(genomeKey(item))
      list.push(item)
    }
  }
  emit('update:selectedGenomes', list)
}

function handleToggleAnnotation(card: SampleOption): void {
  const a = props.sources.annotations.find((item) => item.task_id === card.id)
  if (!a) return
  toggleGenome({
    source_kind: 'annotation',
    source_id: a.task_id,
    label: a.task_name,
    sample_type: a.sample_type,
  })
}

function handleToggleBiobank(card: SampleOption): void {
  const b = props.sources.biobank_samples.find((item) => item.sample_id === card.id)
  if (!b) return
  toggleGenome({
    source_kind: 'biobank',
    source_id: b.sample_id,
    label: b.name,
    sample_id: b.sample_id,
    sample_type: b.sample_type,
  })
}

function removeAt(idx: number): void {
  const list = [...props.selectedGenomes]
  list.splice(idx, 1)
  emit('update:selectedGenomes', list)
}

function moveGenome(idx: number, delta: -1 | 1): void {
  const list = [...props.selectedGenomes]
  const target = idx + delta
  if (target < 0 || target >= list.length) return
  const [moved] = list.splice(idx, 1)
  if (!moved) return
  list.splice(target, 0, moved)
  if (referenceIndex.value === idx) {
    referenceIndex.value = target
  } else if (referenceIndex.value === target) {
    referenceIndex.value = idx
  }
  emit('update:selectedGenomes', list)
}

function onDragStart(idx: number): void {
  draggingIdx.value = idx
}

function onDrop(targetIdx: number): void {
  const from = draggingIdx.value
  draggingIdx.value = null
  if (from === null || from === targetIdx) return
  const list = [...props.selectedGenomes]
  const [moved] = list.splice(from, 1)
  if (!moved) return
  list.splice(targetIdx, 0, moved)
  emit('update:selectedGenomes', list)
}

function setAsReference(idx: number): void {
  referenceIndex.value = idx
}

async function pickLocalFiles(): Promise<void> {
  const nativePaths = await openNativeFileDialog(['fasta', 'gbk'], true)
  if (nativePaths && nativePaths.length > 0) {
    appendLocalPaths(nativePaths)
    return
  }
  localFileInputRef.value?.click()
}

async function onBrowserFilesPicked(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement | null
  const files = input?.files ? Array.from(input.files) : []
  if (!files.length) return
  const resolved = await resolveBatchFilePaths(files)
  appendLocalPaths(resolved.map((item) => item.path).filter(Boolean))
  if (input) input.value = ''
}

function appendLocalPaths(paths: string[]): void {
  const list = [...props.selectedGenomes]
  const seen = new Set(list.map(genomeKey))
  for (const p of paths) {
    if (!p || list.length >= 20) continue
    const stem = (p.split(/[\\/]/).pop() || p).replace(/\.(fasta|fa|fna|fsa|gbk|gbff|gb)$/i, '')
    const item: SyntenyGenomeSource = {
      source_kind: 'file',
      source_id: p,
      label: stem,
      file_path: p,
    }
    if (!seen.has(genomeKey(item))) {
      seen.add(genomeKey(item))
      list.push(item)
    }
  }
  emit('update:selectedGenomes', list)
}

function describeSelectedBadge(item: SyntenyGenomeSource): string {
  if (item.source_kind === 'assembly') {
    const found = props.sources.assemblies.find((a) => a.task_id === item.source_id)
    if (found) {
      const eng = found.engine.toLowerCase().includes('spades') ? 'SPAdes' : found.engine.toUpperCase()
      return `${eng} · ${found.sample_type}`
    }
    return '拼接'
  }
  if (item.source_kind === 'annotation') return '注释'
  if (item.source_kind === 'biobank') return '菌毒种库'
  return '本地'
}

const canSubmit = computed(() => props.selectedGenomes.length >= 2 && !props.isSubmitting)

function handleSubmit(): void {
  if (!canSubmit.value) return
  emit('submit', {
    task_name: props.taskName.trim() || undefined,
    genomes: props.selectedGenomes,
    reference_index: referenceIndex.value,
    align_mode: alignMode.value,
    comparison_scope: comparisonScope.value,
    auto_orient_and_order: autoOrientAndOrder.value,
    auto_circular_shift: autoCircularShift.value,
    primary_only: primaryOnly.value,
    predict_orf_if_missing: predictOrfIfMissing.value,
    include_ani_matrix: includeAniMatrix.value,
    min_identity: minIdentity.value,
    min_alignment_length: minAlignmentLength.value,
    min_block_length: minBlockLength.value,
    evalue: 1e-5,
    max_gap_bp: 0,
    min_island_length: minIslandLength.value,
    async_mode: true,
  })
}

function handleNameKeydown(event: KeyboardEvent): void {
  if (shouldSubmitOnEnter(event) && canSubmit.value) {
    event.preventDefault()
    handleSubmit()
  }
}
</script>

<template>
  <div class="syn-setup">
    <div class="setup-banner">
      <div class="banner-main">
        <div class="banner-title-row">
          <h2>基因组共线性比较分析</h2>
          <div class="engine-badges">
            <span class="cap-pill" :class="{ ok: Boolean(sources.capabilities.blastn) }">
              BLAST+: {{ sources.capabilities.blastn ? '就绪' : '离线降级' }}
            </span>
            <span class="cap-pill" :class="{ ok: sources.capabilities.pyrodigal }">
              原位 ORF 预测: {{ sources.capabilities.pyrodigal ? '可用' : '未安装' }}
            </span>
          </div>
        </div>
        <p>支持多份拼接基因组直接比对，或与注释基因组、菌毒种库样本及本地 FASTA/GBK 混排比较，自动完成多 Contig 参考重排定向与倒位/易位/特异岛检测。</p>
      </div>
    </div>

    <div v-if="handoffNotice" class="handoff-tip">
      {{ handoffNotice }}
    </div>

    <div class="setup-grid">
      <!-- 左栏：多源历史记录卡片选择池 -->
      <section class="panel-card pool-card">
        <BioTabs v-model="activeTab" :items="sourceTabs" aria-label="基因组数据来源">
          <template #extra>
            <button
              type="button"
              class="btn-ghost"
              :disabled="isSourcesLoading"
              @click="emit('refresh-sources')"
            >
              刷新
            </button>
          </template>
        </BioTabs>

        <SearchableSampleSelect
          v-if="activeTab === 'assembly'"
          display-mode="inline"
          :multiple="true"
          :options="assemblyCardItems"
          :selected-ids="selectedAssemblyIds"
          max-height="420px"
          :categories="assemblyCategories"
          :show-sort="true"
          :show-select-all="true"
          search-placeholder="搜索拼接任务名称 / ID / 引擎..."
          empty-text="暂无已完成的拼接任务，请先在「基因组拼接」完成组装或切换「本地文件」导入。"
          item-test-id="synteny-source-item-assembly"
          @toggle="handleToggleAssembly"
          @select-all-visible="handleSelectAllAssemblies"
        />

        <SearchableSampleSelect
          v-else-if="activeTab === 'annotation'"
          display-mode="inline"
          :multiple="true"
          :options="annotationCardItems"
          :selected-ids="selectedAnnotationIds"
          max-height="420px"
          :categories="assemblyCategories"
          :show-sort="true"
          search-placeholder="搜索注释任务名称 / ID..."
          empty-text="暂无已完成的注释任务。"
          item-test-id="synteny-source-item-annotation"
          @toggle="handleToggleAnnotation"
        />

        <SearchableSampleSelect
          v-else-if="activeTab === 'biobank'"
          display-mode="inline"
          :multiple="true"
          :options="biobankCardItems"
          :selected-ids="selectedBiobankIds"
          max-height="420px"
          :show-sort="false"
          search-placeholder="搜索菌株名称 / 编号 / 物种..."
          empty-text="菌毒种库中暂未检测到已关联拼接/注释产物或全基因组序列的样本。"
          item-test-id="synteny-source-item-biobank"
          @toggle="handleToggleBiobank"
        />

        <div v-else class="local-import-box">
          <input
            ref="localFileInputRef"
            type="file"
            multiple
            accept=".fasta,.fa,.fna,.fsa,.gbk,.gbff,.gb"
            class="sr-hidden"
            @change="onBrowserFilesPicked"
          />
          <p>支持批量选择多个本地基因组序列文件（`.fasta` / `.fa` / `.fna` / `.gbk` / `.gbff`），可与系统内拼接或注释任务混合比较。</p>
          <button type="button" class="btn-outline" @click="pickLocalFiles">
            选择本地基因组文件...
          </button>
        </div>
      </section>

      <!-- 右栏：已选基因组轨道编排与参数配置 -->
      <section class="panel-card config-card">
        <div class="panel-head">
          <h3>已选待比对基因组 ({{ selectedGenomes.length }} / 20)</h3>
          <button
            v-if="selectedGenomes.length > 0"
            type="button"
            class="btn-ghost danger-txt"
            @click="emit('update:selectedGenomes', [])"
          >
            清空
          </button>
        </div>

        <BioEmptyState
          v-if="selectedGenomes.length === 0"
          title="尚未选择待比对基因组"
          description="从左侧勾选至少 2 条拼接或注释基因组（第一条默认作为参考基因组，可拖拽调序或切换参考）。"
          compact
          icon="inbox"
        />

        <ul v-else class="selected-list">
          <li
            v-for="(item, idx) in selectedGenomes"
            :key="genomeKey(item)"
            data-testid="synteny-selected-genome"
            class="selected-item"
            :class="{ 'is-ref': idx === referenceIndex }"
            draggable="true"
            @dragstart="onDragStart(idx)"
            @dragover.prevent
            @drop="onDrop(idx)"
          >
            <span class="drag-dot" aria-hidden="true">::</span>
            <span class="order-num">{{ idx + 1 }}</span>
            <div class="sel-info">
              <strong :title="item.label">{{ item.label }}</strong>
              <span class="sel-tag">{{ describeSelectedBadge(item) }}</span>
              <span v-if="idx === referenceIndex" class="ref-badge">参考</span>
            </div>
            <div class="sel-btns">
              <button
                v-if="idx !== referenceIndex"
                type="button"
                class="tiny-btn"
                title="设为参考基因组"
                @click="setAsReference(idx)"
              >
                设参考
              </button>
              <button
                type="button"
                class="tiny-btn"
                :disabled="idx === 0"
                @click="moveGenome(idx, -1)"
              >
                上移
              </button>
              <button
                type="button"
                class="tiny-btn"
                :disabled="idx === selectedGenomes.length - 1"
                @click="moveGenome(idx, 1)"
              >
                下移
              </button>
              <button
                type="button"
                class="tiny-btn danger-txt"
                @click="removeAt(idx)"
              >
                移除
              </button>
            </div>
          </li>
        </ul>

        <div class="params-block">
          <div class="field">
            <label>分析任务名称（留空自动生成）</label>
            <input
              :value="taskName"
              type="text"
              class="neo-input"
              placeholder="例如：嗜水气单胞菌 4 株共线性比较"
              @input="emit('update:taskName', ($event.target as HTMLInputElement).value)"
              @keydown="handleNameKeydown"
            />
          </div>

          <div class="field-row">
            <div class="field">
              <label>比对模式</label>
              <select v-model="alignMode" class="neo-select">
                <option value="auto">自动选择（推荐）</option>
                <option value="blastn">核酸全基因组 (blastn)</option>
                <option value="hybrid">核酸 + 蛋白混合 (hybrid)</option>
                <option value="tblastx">六框翻译 (tblastx)</option>
                <option value="protein">蛋白同源 (blastp)</option>
              </select>
            </div>
            <div class="field">
              <label>比对范围</label>
              <select v-model="comparisonScope" class="neo-select">
                <option value="adjacent">相邻轨道成对</option>
                <option value="reference">全部对参考基因组</option>
                <option value="all_vs_all">全两两比对</option>
              </select>
            </div>
          </div>

          <div class="switches">
            <label class="chk-line">
              <input v-model="primaryOnly" data-testid="synteny-primary-only-checkbox" type="checkbox" />
              <span>仅保留 1-对-1 主共线性（自动过滤多拷贝重复交叉匹配）</span>
            </label>
            <label class="chk-line">
              <input v-model="autoOrientAndOrder" type="checkbox" />
              <span>多 Contig 拼接草图按参考自动重排与定向</span>
            </label>
            <label class="chk-line">
              <input v-model="autoCircularShift" type="checkbox" />
              <span>环状基因组与质粒自动对齐参考起点</span>
            </label>
            <label class="chk-line">
              <input v-model="includeAniMatrix" type="checkbox" />
              <span>同步计算成对全基因组 ANI 与覆盖度矩阵</span>
            </label>
            <label v-if="sources.capabilities.pyrodigal" class="chk-line">
              <input v-model="predictOrfIfMissing" type="checkbox" />
              <span>为未注释拼接 FASTA 快速原位预测基因轨道</span>
            </label>
          </div>

          <BioCard
            title="高级阈值参数"
            subtitle="一致度 / 最小区块 / 特异岛"
            collapsible
            default-collapsed
          >
            <div class="adv-grid">
              <div class="field">
                <label>最小一致度 (%)</label>
                <input v-model.number="minIdentity" type="number" min="15" max="100" class="neo-input" />
              </div>
              <div class="field">
                <label>最小片段长度 (bp)</label>
                <input v-model.number="minAlignmentLength" type="number" min="50" max="50000" class="neo-input" />
              </div>
              <div class="field">
                <label>最小共线性区块 (bp)</label>
                <input v-model.number="minBlockLength" type="number" min="100" max="100000" class="neo-input" />
              </div>
              <div class="field">
                <label>最小特异岛长度 (bp)</label>
                <input v-model.number="minIslandLength" type="number" min="200" max="100000" class="neo-input" />
              </div>
            </div>
          </BioCard>

          <button
            type="button"
            data-testid="synteny-submit-btn"
            class="btn-submit"
            :disabled="!canSubmit"
            @click="handleSubmit"
          >
            {{ isSubmitting ? '正在提交共线性任务...' : `开始共线性分析 (${selectedGenomes.length} 条基因组)` }}
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.syn-setup {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
  min-width: 0;
  box-sizing: border-box;
  overflow-x: hidden;
}
.setup-banner {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 12px 16px;
  min-width: 0;
  box-sizing: border-box;
}
.banner-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.banner-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.setup-banner h2 {
  margin: 0;
  font-size: 15px;
  color: var(--text-strong);
}
.setup-banner p {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.45;
}
.engine-badges {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.cap-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-subtle);
  color: var(--text-muted);
  white-space: nowrap;
}
.cap-pill.ok {
  background: var(--tone-success-bg);
  color: var(--tone-success-fg);
}
.handoff-tip {
  background: var(--tone-info-bg);
  border: 1px solid var(--tone-info-border);
  color: var(--tone-info-fg);
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12px;
}
.setup-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  width: 100%;
  min-width: 0;
}
@media (max-width: 1220px) {
  .setup-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
.panel-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border-bottom: 1px solid var(--border-light);
  padding-bottom: 8px;
  min-width: 0;
}
.panel-head h3 {
  margin: 0;
  font-size: 13px;
  color: var(--text-strong);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.btn-ghost {
  border: 1px solid var(--border-color);
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
}
.btn-ghost:hover {
  border-color: var(--accent-blue);
  color: var(--accent-blue);
}
.danger-txt {
  color: var(--accent-red);
}
.local-import-box {
  padding: 20px 14px;
  text-align: center;
  background: var(--bg-surface);
  border: 1px dashed var(--text-subtle);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--text-secondary);
}
.btn-outline {
  border: 1px solid var(--accent-blue);
  background: var(--bg-card);
  color: var(--accent-blue);
  padding: 6px 14px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.btn-outline:hover {
  background: var(--accent-blue-soft);
}
.sr-hidden {
  display: none;
}
.selected-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 210px;
  overflow-y: auto;
  overflow-x: hidden;
}
.selected-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--border-color);
  border-radius: 7px;
  background: var(--bg-surface);
  font-size: 12px;
  min-width: 0;
  box-sizing: border-box;
}
.selected-item.is-ref {
  border-color: var(--accent-blue);
  background: var(--accent-blue-soft);
}
.drag-dot {
  color: var(--text-subtle);
  cursor: grab;
  font-weight: 700;
  flex-shrink: 0;
}
.order-num {
  width: 18px;
  height: 18px;
  border-radius: 4px;
  background: var(--border-color);
  color: var(--text-primary);
  font-size: 10.5px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.sel-info {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.sel-info strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 150px;
  color: var(--text-strong);
}
.sel-tag {
  font-size: 10px;
  background: var(--border-color);
  color: var(--text-secondary);
  padding: 1px 5px;
  border-radius: 3px;
  flex-shrink: 0;
  white-space: nowrap;
}
.ref-badge {
  font-size: 10px;
  background: var(--accent-blue);
  color: var(--bg-card);
  padding: 1px 5px;
  border-radius: 3px;
  font-weight: 700;
  flex-shrink: 0;
}
.sel-btns {
  display: flex;
  gap: 3px;
  flex-shrink: 0;
}
.tiny-btn {
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  color: var(--text-secondary);
  font-size: 10px;
  padding: 2px 5px;
  border-radius: 4px;
  cursor: pointer;
  white-space: nowrap;
}
.tiny-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.params-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--border-light);
  min-width: 0;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.field label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-secondary);
}
.field-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  min-width: 0;
}
.neo-input,
.neo-select {
  width: 100%;
  min-width: 0;
  max-width: 100%;
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  font-size: 12px;
  background: var(--bg-card);
  box-sizing: border-box;
  overflow: hidden;
  text-overflow: ellipsis;
}
.switches {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.chk-line {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--text-primary);
  cursor: pointer;
}
.adv-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 8px;
  padding: 10px;
  background: var(--bg-surface);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  min-width: 0;
}
.btn-submit {
  width: 100%;
  height: 38px;
  border: none;
  border-radius: 8px;
  background: var(--accent-blue);
  color: var(--bg-card);
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}
.btn-submit:hover:not(:disabled) {
  background: var(--accent-blue-hover);
}
.btn-submit:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
