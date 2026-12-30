<script setup lang="ts">
/**
 * FigureStudioView - 科研绘图工坊统一工具组工作台
 * 将系统发育树构建与多环出版出图，以及六大噬菌体顶刊核心图型整合为模块化卡片工具组。
 */
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from '../locales'
import AsyncModuleLoading from '../components/common/AsyncModuleLoading.vue'
import AsyncModuleError from '../components/common/AsyncModuleError.vue'
import CitationsDialog from '../components/common/CitationsDialog.vue'
import WorkbenchHubLayout from '../components/layout/WorkbenchHubLayout.vue'

const asyncOpts = {
  loadingComponent: AsyncModuleLoading,
  errorComponent: AsyncModuleError,
  delay: 150,
}

const PhyloWorkbench = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/phylo/components/PhyloWorkbench.vue'),
})
const DiversityWindowTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/DiversityWindowTool.vue'),
})
const GeneNetworkTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/GeneNetworkTool.vue'),
})
const GenomeMapTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/GenomeMapTool.vue'),
})
const HostMatrixTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/HostMatrixTool.vue'),
})
const GeneAbundanceTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/GeneAbundanceTool.vue'),
})
const SyntenyRibbonTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/SyntenyRibbonTool.vue'),
})
const ViridicHeatmapTool = defineAsyncComponent({
  ...asyncOpts,
  loader: () => import('../modules/figure_studio/components/ViridicHeatmapTool.vue'),
})

type StudioToolId =
  | 'phylo_tree'
  | 'viridic_heatmap'
  | 'genome_map'
  | 'synteny_ribbon'
  | 'diversity_window'
  | 'gene_network'
  | 'host_matrix'
  | 'gene_abundance'

interface StudioToolCard {
  id: StudioToolId
  title: string
  journalRef: string
  description: string
  iconType: 'tree' | 'heatmap' | 'circmap' | 'synteny' | 'diversity' | 'network' | 'matrix' | 'abundance'
}

const { t } = useI18n()

const tools = computed<StudioToolCard[]>(() => [
  {
    id: 'phylo_tree',
    title: t('studio.tool.phylo_tree.title'),
    journalRef: 'Nature Micro / Nat Commun / iTOL',
    description: t('studio.tool.phylo_tree.desc'),
    iconType: 'tree',
  },
  {
    id: 'viridic_heatmap',
    title: t('studio.tool.viridic_heatmap.title'),
    journalRef: 'Viruses (VIRIDIC) / Nat Commun',
    description: t('studio.tool.viridic_heatmap.desc'),
    iconType: 'heatmap',
  },
  {
    id: 'genome_map',
    title: t('studio.tool.genome_map.title'),
    journalRef: 'CGView / Proksee / LoVis4u',
    description: t('studio.tool.genome_map.desc'),
    iconType: 'circmap',
  },
  {
    id: 'synteny_ribbon',
    title: t('studio.tool.synteny_ribbon.title'),
    journalRef: 'NAR LoVis4u (2025) / clinker',
    description: t('studio.tool.synteny_ribbon.desc'),
    iconType: 'synteny',
  },
  {
    id: 'diversity_window',
    title: t('studio.tool.diversity_window.title'),
    journalRef: 'Nature Communications (2024)',
    description: t('studio.tool.diversity_window.desc'),
    iconType: 'diversity',
  },
  {
    id: 'gene_network',
    title: t('studio.tool.gene_network.title'),
    journalRef: 'Nat Biotech vConTACT2 / Nat Commun',
    description: t('studio.tool.gene_network.desc'),
    iconType: 'network',
  },
  {
    id: 'host_matrix',
    title: t('studio.tool.host_matrix.title'),
    journalRef: 'Nature Commun DepoCatalog / EOP',
    description: t('studio.tool.host_matrix.desc'),
    iconType: 'matrix',
  },
  {
    id: 'gene_abundance',
    title: t('studio.tool.gene_abundance.title'),
    journalRef: 'GO / PHROGs / Facet Bar',
    description: t('studio.tool.gene_abundance.desc'),
    iconType: 'abundance',
  },
])

const STUDIO_TOOL_ROUTES: Record<StudioToolId, string> = {
  phylo_tree: '/studio/phylo-tree',
  viridic_heatmap: '/studio/viridic',
  genome_map: '/studio/genome-map',
  synteny_ribbon: '/studio/synteny',
  diversity_window: '/studio/diversity',
  gene_network: '/studio/gene-network',
  host_matrix: '/studio/host-matrix',
  gene_abundance: '/studio/gene-abundance',
}

const STUDIO_QUERY_ALIASES: Record<string, StudioToolId> = {
  'phylo-tree': 'phylo_tree',
  viridic: 'viridic_heatmap',
  'genome-map': 'genome_map',
  synteny: 'synteny_ribbon',
  diversity: 'diversity_window',
  'gene-network': 'gene_network',
  'host-matrix': 'host_matrix',
  'gene-abundance': 'gene_abundance',
}

const route = useRoute() as ReturnType<typeof useRoute> | undefined
const router = useRouter() as ReturnType<typeof useRouter> | undefined

function toStudioToolId(raw: unknown): StudioToolId | null {
  if (typeof raw !== 'string') return null
  if (Object.prototype.hasOwnProperty.call(STUDIO_TOOL_ROUTES, raw)) {
    return raw as StudioToolId
  }
  return STUDIO_QUERY_ALIASES[raw] ?? null
}

function resolveToolFromRoute(): StudioToolId | null {
  const fromMeta = toStudioToolId(route?.meta?.hubTool)
  if (fromMeta) return fromMeta
  const rawQuery = route?.query?.tool
  const queryVal = Array.isArray(rawQuery) ? rawQuery[0] : rawQuery
  return toStudioToolId(queryVal)
}

function navigateStudioRoute(id: StudioToolId | null): void {
  if (!router || typeof router.push !== 'function') return
  const targetPath = id ? STUDIO_TOOL_ROUTES[id] : '/studio'
  if (route?.path === targetPath && !(id === null && route?.query?.tool)) return
  void Promise.resolve(router.push(targetPath)).catch(() => {
    // 路由导航中止或无路由实例时保持本地状态可用
  })
}

const activeTool = ref<StudioToolId | null>(null)
const showCitationsDialog = ref(false)
const currentToolObj = computed(() => tools.value.find((tItem) => tItem.id === activeTool.value) ?? null)

watch(
  [() => route?.path, () => route?.meta?.hubTool, () => route?.query?.tool],
  () => {
    if (!route) return
    activeTool.value = resolveToolFromRoute()
  },
  { immediate: true }
)

function selectTool(id: StudioToolId): void {
  activeTool.value = id
  navigateStudioRoute(id)
}

function handleBackToHub(): void {
  activeTool.value = null
  navigateStudioRoute(null)
}
</script>

<template>
  <WorkbenchHubLayout
    :title="currentToolObj ? currentToolObj.title : t('studio.hub.title')"
    :subtitle="
      currentToolObj
        ? `${currentToolObj.journalRef} · ${t('studio.hub.tool_subtitle_suffix')}`
        : t('studio.hub.subtitle')
    "
    :active="Boolean(activeTool)"
    :active-title="currentToolObj ? currentToolObj.title : ''"
    :stat-label="t('studio.hub.stat_label')"
    :stat-value="tools.length"
    :back-label="t('studio.hub.back_label')"
    accent="teal"
    grid-min-width="290px"
    :lock-workspace-height="true"
    @back="handleBackToHub"
  >
    <template #header-extra>
      <button type="button" class="citations-btn" @click="showCitationsDialog = true">
        {{ t('studio.hub.citations_btn') }}
      </button>
    </template>

    <template #grid>
      <button
        v-for="tool in tools"
        :key="tool.id"
        type="button"
        class="tool-card"
        @click="selectTool(tool.id)"
      >
        <div class="tool-icon-mini">
          <svg v-if="tool.iconType === 'tree'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#0f766e" stroke-width="2.1">
            <path d="M5 4v16" />
            <path d="M5 7h7v-2h5" />
            <path d="M5 7h7v3h5" />
            <path d="M5 17h6v-2h6" />
            <path d="M5 17h6v3h6" />
          </svg>
          <svg v-else-if="tool.iconType === 'heatmap'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#0284c7" stroke-width="2.0">
            <rect x="3" y="3" width="6" height="6" fill="#bae6fd" />
            <rect x="9" y="3" width="6" height="6" fill="#0284c7" />
            <rect x="15" y="3" width="6" height="6" fill="#065f46" />
            <rect x="3" y="9" width="6" height="6" fill="#fed7aa" />
            <rect x="9" y="9" width="6" height="6" fill="#0284c7" />
            <rect x="15" y="9" width="6" height="6" fill="#38bdf8" />
            <rect x="3" y="15" width="6" height="6" fill="#fb923c" />
            <rect x="9" y="15" width="6" height="6" fill="#fed7aa" />
            <rect x="15" y="15" width="6" height="6" fill="#065f46" />
          </svg>
          <svg v-else-if="tool.iconType === 'circmap'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#7c3aed" stroke-width="2.1">
            <circle cx="12" cy="12" r="9" />
            <circle cx="12" cy="12" r="5" stroke-dasharray="4 2" />
            <path d="M12 3a9 9 0 0 1 8.5 6" stroke="#16a34a" stroke-width="2.6" />
          </svg>
          <svg v-else-if="tool.iconType === 'synteny'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#2563eb" stroke-width="2.0">
            <path d="M3 6h6l2 2-2 2H3z" />
            <path d="M13 6h6l2 2-2 2h-6z" />
            <path d="M3 16h6l2 2-2 2H3z" />
            <path d="M14 16h5l2 2-2 2h-5z" />
            <path d="M6 10l0 6M16 10l1 6" stroke="#94a3b8" stroke-width="1.5" />
          </svg>
          <svg v-else-if="tool.iconType === 'diversity'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#dc2626" stroke-width="2.1">
            <path d="M2 14h3l2-7 3 9 3-11 2 9h7" />
            <rect x="3" y="17" width="18" height="3" rx="1" stroke="#334155" />
          </svg>
          <svg v-else-if="tool.iconType === 'network'" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#d97706" stroke-width="2.1">
            <circle cx="12" cy="12" r="2.5" fill="#dc2626" stroke="#dc2626" />
            <circle cx="5" cy="7" r="2" />
            <circle cx="19" cy="7" r="2" />
            <circle cx="6" cy="18" r="2" />
            <circle cx="18" cy="18" r="2" />
            <path d="M7 8l3 2.5M17 8l-3 2.5M7.5 16.5l3-3M16.5 16.5l-3-3" />
          </svg>
          <svg v-else-if="tool.iconType === 'abundance'" width="22" height="22" viewBox="0 0 24 24" fill="none">
            <rect x="3" y="3" width="8" height="2.4" rx="0.5" fill="#cbd5e1" />
            <rect x="13" y="3" width="8" height="2.4" rx="0.5" fill="#cbd5e1" />
            <rect x="3" y="7" width="7" height="2.6" rx="0.5" fill="#ff5252" />
            <rect x="13" y="7" width="8" height="2.6" rx="0.5" fill="#ff5252" />
            <rect x="3" y="10.8" width="4.5" height="2.6" rx="0.5" fill="#ff5252" />
            <rect x="13" y="10.8" width="5.5" height="2.6" rx="0.5" fill="#ff5252" />
            <rect x="3" y="14.8" width="8" height="2.6" rx="0.5" fill="#8ec41c" />
            <rect x="13" y="14.8" width="7.2" height="2.6" rx="0.5" fill="#8ec41c" />
            <rect x="3" y="18.6" width="5.2" height="2.6" rx="0.5" fill="#297eb8" />
            <rect x="13" y="18.6" width="6.5" height="2.6" rx="0.5" fill="#297eb8" />
          </svg>
          <svg v-else width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#4f46e5" stroke-width="2.0">
            <path d="M3 7h3v10H3" />
            <rect x="9" y="5" width="4" height="4" fill="#6d326d" />
            <rect x="13" y="5" width="4" height="4" fill="#e8c4c4" />
            <rect x="17" y="5" width="4" height="4" fill="#f8f6ed" />
            <rect x="9" y="9" width="4" height="4" fill="#b86b91" />
            <rect x="13" y="9" width="4" height="4" fill="#6d326d" />
            <rect x="17" y="9" width="4" height="4" fill="#e8c4c4" />
            <path d="M11 19v-3h8v3" />
          </svg>
        </div>
        <div class="tool-body">
          <div class="tool-title-row">
            <h3>{{ tool.title }}</h3>
          </div>
          <div class="tool-journal-badge">{{ tool.journalRef }}</div>
          <p class="tool-desc">{{ tool.description }}</p>
        </div>
      </button>
    </template>

    <template #workspace>
      <PhyloWorkbench v-if="activeTool === 'phylo_tree'" />
      <ViridicHeatmapTool v-else-if="activeTool === 'viridic_heatmap'" />
      <GenomeMapTool v-else-if="activeTool === 'genome_map'" />
      <SyntenyRibbonTool v-else-if="activeTool === 'synteny_ribbon'" />
      <DiversityWindowTool v-else-if="activeTool === 'diversity_window'" />
      <GeneNetworkTool v-else-if="activeTool === 'gene_network'" />
      <HostMatrixTool v-else-if="activeTool === 'host_matrix'" />
      <GeneAbundanceTool v-else-if="activeTool === 'gene_abundance'" />
    </template>
  </WorkbenchHubLayout>
  <CitationsDialog v-model:open="showCitationsDialog" default-module="figure_studio" />
</template>

<style scoped>
.citations-btn { background: var(--tone-teal-bg); border: 1px solid var(--tone-teal-border); color: var(--tone-teal-fg); padding: 6px 12px; border-radius: var(--radius-sm); font-size: 12px; font-weight: 600; cursor: pointer; }
.citations-btn:hover { background: var(--tone-teal-border); }
.tool-card { width: 100%; text-align: left; background: var(--bg-card); border: 1px solid var(--border-color); border-radius: var(--radius-lg); padding: 14px 16px; cursor: pointer; transition: all var(--bio-transition-base); display: flex; align-items: flex-start; gap: 12px; }
.tool-card:hover { border-color: var(--tone-teal-fg); background: var(--tone-teal-bg); box-shadow: var(--shadow-md); transform: translateY(-2px); }
.tool-icon-mini { width: 40px; height: 40px; background: var(--bg-surface); border-radius: var(--radius-md); display: flex; align-items: center; justify-content: center; flex-shrink: 0; border: 1px solid var(--border-color); }
.tool-body { flex: 1; min-width: 0; }
.tool-title-row h3 { margin: 0 0 3px; font-size: 14px; color: var(--text-primary); font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tool-journal-badge { display: inline-block; font-size: 10px; font-weight: 600; color: var(--tone-teal-fg); background: var(--tone-teal-bg); border: 1px solid var(--tone-teal-border); padding: 1px 6px; border-radius: var(--radius-pill); margin-bottom: 5px; }
.tool-desc { margin: 0; color: var(--text-muted); font-size: 12px; line-height: 1.45; display: -webkit-box; -webkit-line-clamp: 3; line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
</style>
