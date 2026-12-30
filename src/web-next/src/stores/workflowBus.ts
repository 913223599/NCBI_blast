/**
 * 全局跨模块数据流转总线 (Pinia Store)
 * 负责在序列比对、组装、注释、噬菌体发现/结构、比较基因组、Figure Studio 与菌株库之间
 * 进行标准化的产物传递、单次消费语义 (防 KeepAlive 覆盖) 与安全路由跳转。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'
import { createLogger } from '../utils/logger'

const logger = createLogger('WorkflowBus')

export type ArtifactKind =
  | 'fasta'
  | 'gbk'
  | 'gff3'
  | 'newick'
  | 'tsv'
  | 'host_matrix'
  | 'sample_ids'
  | 'contig_subset'

export type WorkflowTargetModule =
  | 'blast'
  | 'assembly'
  | 'annotation'
  | 'phage_discovery'
  | 'phage_structure'
  | 'pan_genomics'
  | 'synteny'
  | 'viewer'
  | 'phylo'
  | 'studio_genome_map'
  | 'studio_synteny'
  | 'studio_diversity'
  | 'studio_viridic'
  | 'studio_gene_network'
  | 'studio_host_matrix'
  | 'studio_gene_abundance'
  | 'matching_predict'
  | 'strain'

export interface ArtifactRef {
  id: string
  kind: ArtifactKind
  label: string
  sourceModule: string
  sourceTaskId?: string
  sampleId?: string
  sampleIds?: string[]
  filePath?: string
  gbkPath?: string
  fastaPath?: string
  newickText?: string
  matrixCsv?: string
  sequenceText?: string
  metadata?: Record<string, unknown>
  createdAt: string
}

export type ArtifactInput = Omit<ArtifactRef, 'id' | 'createdAt'>

export interface WorkflowTransferRecord {
  id: string
  target: WorkflowTargetModule
  routePath: string
  artifact: ArtifactRef
  createdAt: string
}

export interface WorkflowRouterLike {
  push: (to: string) => unknown
}

export interface WorkflowTargetMeta {
  module: WorkflowTargetModule
  label: string
  group: string
  routePath: string
}

export const WORKFLOW_ROUTE_MAP: Record<WorkflowTargetModule, string> = {
  blast: '/sequence/blast',
  assembly: '/genome/assembly',
  annotation: '/genome/annotation',
  phage_discovery: '/genome/phage-discovery',
  phage_structure: '/genome/phage-structure',
  viewer: '/genome/viewer',
  pan_genomics: '/comparative/pan-genomics',
  synteny: '/comparative/synteny',
  phylo: '/comparative/phylo',
  studio_genome_map: '/studio/genome-map',
  studio_synteny: '/studio/synteny',
  studio_diversity: '/studio/diversity',
  studio_viridic: '/studio/viridic',
  studio_gene_network: '/studio/gene-network',
  studio_host_matrix: '/studio/host-matrix',
  studio_gene_abundance: '/studio/gene-abundance',
  matching_predict: '/strain/matching',
  strain: '/strain',
}

export const WORKFLOW_TARGET_META: Record<WorkflowTargetModule, WorkflowTargetMeta> = {
  blast: {
    module: 'blast',
    label: 'BLAST 序列比对',
    group: '序列分析',
    routePath: WORKFLOW_ROUTE_MAP.blast,
  },
  assembly: {
    module: 'assembly',
    label: '基因组拼接',
    group: '基因组分析',
    routePath: WORKFLOW_ROUTE_MAP.assembly,
  },
  annotation: {
    module: 'annotation',
    label: '功能注释',
    group: '基因组分析',
    routePath: WORKFLOW_ROUTE_MAP.annotation,
  },
  phage_discovery: {
    module: 'phage_discovery',
    label: '前噬菌体扫描',
    group: '基因组分析',
    routePath: WORKFLOW_ROUTE_MAP.phage_discovery,
  },
  phage_structure: {
    module: 'phage_structure',
    label: '噬菌体结构预测',
    group: '基因组分析',
    routePath: WORKFLOW_ROUTE_MAP.phage_structure,
  },
  viewer: {
    module: 'viewer',
    label: '基因组图谱浏览器',
    group: '基因组分析',
    routePath: WORKFLOW_ROUTE_MAP.viewer,
  },
  pan_genomics: {
    module: 'pan_genomics',
    label: '泛基因组分析',
    group: '比较基因组',
    routePath: WORKFLOW_ROUTE_MAP.pan_genomics,
  },
  synteny: {
    module: 'synteny',
    label: '基因组共线性分析',
    group: '比较基因组',
    routePath: WORKFLOW_ROUTE_MAP.synteny,
  },
  phylo: {
    module: 'phylo',
    label: '系统发育树',
    group: '比较基因组',
    routePath: WORKFLOW_ROUTE_MAP.phylo,
  },
  studio_genome_map: {
    module: 'studio_genome_map',
    label: 'Figure Studio · 圈图与图谱',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_genome_map,
  },
  studio_synteny: {
    module: 'studio_synteny',
    label: 'Figure Studio · 共线性分析',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_synteny,
  },
  studio_diversity: {
    module: 'studio_diversity',
    label: 'Figure Studio · 多样性分析',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_diversity,
  },
  studio_viridic: {
    module: 'studio_viridic',
    label: 'Figure Studio · VIRIDIC 相似性',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_viridic,
  },
  studio_gene_network: {
    module: 'studio_gene_network',
    label: 'Figure Studio · 基因共享网络',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_gene_network,
  },
  studio_host_matrix: {
    module: 'studio_host_matrix',
    label: 'Figure Studio · 宿主范围矩阵',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_host_matrix,
  },
  studio_gene_abundance: {
    module: 'studio_gene_abundance',
    label: 'Figure Studio · 基因类别丰度图',
    group: '科研绘图',
    routePath: WORKFLOW_ROUTE_MAP.studio_gene_abundance,
  },
  matching_predict: {
    module: 'matching_predict',
    label: '配型谱 · 预测宿主谱',
    group: '数据管理',
    routePath: WORKFLOW_ROUTE_MAP.matching_predict,
  },
  strain: {
    module: 'strain',
    label: '菌株/样本档案库',
    group: '数据管理',
    routePath: WORKFLOW_ROUTE_MAP.strain,
  },
}

const RECOMMENDED_TARGETS_BY_KIND: Record<ArtifactKind, WorkflowTargetModule[]> = {
  fasta: [
    'annotation',
    'synteny',
    'phage_discovery',
    'blast',
    'phylo',
    'phage_structure',
    'studio_viridic',
    'studio_synteny',
    'viewer',
    'strain',
  ],
  gbk: [
    'viewer',
    'synteny',
    'studio_genome_map',
    'studio_gene_abundance',
    'studio_synteny',
    'phage_structure',
    'pan_genomics',
    'phage_discovery',
    'studio_gene_network',
    'strain',
  ],
  gff3: ['viewer', 'synteny', 'studio_genome_map', 'studio_synteny', 'pan_genomics'],
  newick: ['phylo', 'studio_host_matrix', 'studio_diversity'],
  tsv: ['studio_gene_abundance', 'studio_diversity', 'studio_host_matrix', 'studio_gene_network', 'strain'],
  host_matrix: ['studio_host_matrix', 'studio_diversity', 'phylo'],
  sample_ids: [
    'synteny',
    'pan_genomics',
    'phylo',
    'studio_viridic',
    'studio_synteny',
    'studio_diversity',
    'studio_gene_network',
    'studio_host_matrix',
    'strain',
  ],
  contig_subset: [
    'annotation',
    'phage_discovery',
    'phage_structure',
    'blast',
    'viewer',
    'phylo',
  ],
}

export function getRecommendedTargets(kind: ArtifactKind): WorkflowTargetModule[] {
  return [...(RECOMMENDED_TARGETS_BY_KIND[kind] ?? [])]
}

export function getWorkflowTargetMeta(target: WorkflowTargetModule): WorkflowTargetMeta {
  return WORKFLOW_TARGET_META[target]
}

const MAX_RECENT_TRANSFERS = 20
let artifactSeq = 0

function generateArtifactId(): string {
  artifactSeq += 1
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `wf_${crypto.randomUUID()}`
  }
  return `wf_${Date.now()}_${artifactSeq}`
}

export const useWorkflowBusStore = defineStore('workflowBus', () => {
  const pendingByTarget = ref<Partial<Record<WorkflowTargetModule, ArtifactRef>>>({})
  const recentTransfers = ref<WorkflowTransferRecord[]>([])
  let registeredRouter: WorkflowRouterLike | null = null

  function registerRouter(router: WorkflowRouterLike | null): void {
    registeredRouter = router
  }

  function dispatchTo(
    target: WorkflowTargetModule,
    artifactInput: ArtifactInput,
    options?: { navigate?: boolean }
  ): ArtifactRef {
    const now = new Date().toISOString()
    const artifact: ArtifactRef = {
      ...artifactInput,
      sampleIds: artifactInput.sampleIds ? [...artifactInput.sampleIds] : undefined,
      metadata: artifactInput.metadata ? { ...artifactInput.metadata } : undefined,
      id: generateArtifactId(),
      createdAt: now,
    }

    const routePath = WORKFLOW_ROUTE_MAP[target]
    pendingByTarget.value = {
      ...pendingByTarget.value,
      [target]: artifact,
    }

    const record: WorkflowTransferRecord = {
      id: artifact.id,
      target,
      routePath,
      artifact,
      createdAt: now,
    }

    const nextHistory = [record, ...recentTransfers.value]
    recentTransfers.value =
      nextHistory.length > MAX_RECENT_TRANSFERS
        ? nextHistory.slice(0, MAX_RECENT_TRANSFERS)
        : nextHistory

    if (options?.navigate !== false && registeredRouter && typeof registeredRouter.push === 'function') {
      try {
        const navResult = registeredRouter.push(routePath)
        if (navResult && typeof (navResult as Promise<unknown>).catch === 'function') {
          void (navResult as Promise<unknown>).catch((err: unknown) => {
            logger.warn(`流转路由跳转失败 (${routePath}):`, err)
          })
        }
      } catch (err) {
        logger.warn(`流转路由跳转异常 (${routePath}):`, err)
      }
    }

    return artifact
  }

  function peek(target: WorkflowTargetModule): ArtifactRef | null {
    return pendingByTarget.value[target] ?? null
  }

  function consume(target: WorkflowTargetModule): ArtifactRef | null {
    const existing = pendingByTarget.value[target] ?? null
    if (!existing) return null

    const nextPending = { ...pendingByTarget.value }
    delete nextPending[target]
    pendingByTarget.value = nextPending
    return existing
  }

  function clearTarget(target: WorkflowTargetModule): void {
    if (!pendingByTarget.value[target]) return
    const nextPending = { ...pendingByTarget.value }
    delete nextPending[target]
    pendingByTarget.value = nextPending
  }

  function clearAll(): void {
    pendingByTarget.value = {}
    recentTransfers.value = []
  }

  return {
    pendingByTarget,
    recentTransfers,
    registerRouter,
    dispatchTo,
    peek,
    consume,
    clearTarget,
    clearAll,
  }
})
