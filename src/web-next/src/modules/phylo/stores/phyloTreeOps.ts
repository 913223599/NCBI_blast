/**
 * phyloTreeOps.ts - 系统发育树拓扑交互操作（定根、修剪、恢复）控制器
 */
import type { Ref, ShallowRef } from 'vue'
import { phyloApi } from '../api/phyloApi'
import type { PhyloTreeModel } from '../core/TreeModel'
import type { PhyloJobRecord } from '../types/phylo'

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

export interface PhyloTreeOpsContext {
  currentJob: Ref<PhyloJobRecord | null>
  rawNewick: Ref<string>
  originalNewick: Ref<string>
  treeModel: ShallowRef<PhyloTreeModel>
  treeRevision: Ref<number>
  prunedLeafNames: Ref<string[]>
  loadNewickIntoViewer: (newick: string, job: PhyloJobRecord | null, preserveOriginal?: boolean) => void
  refreshHistory: () => Promise<void>
  notify: (message: string, type: 'success' | 'info' | 'warning' | 'error') => void
}

export function createPhyloTreeOps(ctx: PhyloTreeOpsContext) {
  async function rerootMidpoint(): Promise<void> {
    if (!ctx.treeModel.value.root) return
    if (ctx.currentJob.value) {
      try {
        const updated = await phyloApi.rerootJob(ctx.currentJob.value.job_id, 'midpoint')
        if (updated.newick) {
          ctx.loadNewickIntoViewer(updated.newick, updated, true)
          await ctx.refreshHistory()
          ctx.notify('已完成中点定根', 'success')
          return
        }
      } catch (e: unknown) {
        ctx.notify(`后端重定根失败，已切换前端本地计算: ${errMsg(e)}`, 'warning')
      }
    }
    ctx.treeModel.value.rerootMidpoint()
    ctx.rawNewick.value = ctx.treeModel.value.toNewick()
    ctx.treeRevision.value++
  }

  async function rerootOutgroup(nodeName: string): Promise<void> {
    if (!ctx.treeModel.value.root || !nodeName) return
    if (ctx.currentJob.value) {
      try {
        const updated = await phyloApi.rerootJob(ctx.currentJob.value.job_id, 'outgroup', nodeName)
        if (updated.newick) {
          ctx.loadNewickIntoViewer(updated.newick, updated, true)
          await ctx.refreshHistory()
          ctx.notify(`已将 [${nodeName}] 设为外群重定根`, 'success')
          return
        }
      } catch (e: unknown) {
        ctx.notify(`外群定根失败: ${errMsg(e)}`, 'error')
        return
      }
    }
    const target = Array.from(ctx.treeModel.value.nodesById.values()).find(
      (n) => n.isLeaf && n.name === nodeName
    )
    if (target) {
      ctx.treeModel.value.rerootOutgroup(target.id)
      ctx.rawNewick.value = ctx.treeModel.value.toNewick()
      ctx.treeRevision.value++
    }
  }

  async function pruneNode(nodeId: string): Promise<void> {
    const node = ctx.treeModel.value.nodesById.get(nodeId)
    if (!node) return
    const names = ctx.treeModel.value.leafNamesUnder(nodeId)
    if (names.length === 0) return
    if (ctx.treeModel.value.allLeafNames().length - names.length < 2) {
      ctx.notify('至少需要保留 2 个条目，无法继续剔除', 'warning')
      return
    }

    if (ctx.currentJob.value) {
      try {
        const updated = await phyloApi.pruneJob(ctx.currentJob.value.job_id, names)
        if (updated.newick) {
          ctx.loadNewickIntoViewer(updated.newick, updated, true)
          await ctx.refreshHistory()
          ctx.notify(`已剔除 ${names.length} 个条目，已生成图件需重新渲染`, 'success')
          return
        }
      } catch (e: unknown) {
        ctx.notify(`后端修剪失败，已切换前端本地修剪: ${errMsg(e)}`, 'warning')
      }
    }

    const removed = ctx.treeModel.value.pruneLeaves(names)
    if (removed.length === 0) return
    ctx.prunedLeafNames.value = Array.from(new Set([...ctx.prunedLeafNames.value, ...removed]))
    ctx.rawNewick.value = ctx.treeModel.value.toNewick()
    ctx.treeRevision.value++
    ctx.notify(`已在前端本地剔除 ${removed.length} 个条目（未写入任务记录）`, 'warning')
  }

  async function restorePrunedTree(): Promise<void> {
    if (ctx.currentJob.value && ctx.prunedLeafNames.value.length > 0) {
      try {
        const updated = await phyloApi.pruneJob(ctx.currentJob.value.job_id, [], true)
        if (updated.newick) {
          ctx.loadNewickIntoViewer(updated.newick, updated, true)
          await ctx.refreshHistory()
          ctx.notify('已还原修剪前的完整进化树', 'success')
          return
        }
      } catch (e: unknown) {
        if (!ctx.originalNewick.value) {
          ctx.notify(`撤销修剪失败: ${errMsg(e)}`, 'error')
          return
        }
        ctx.notify(`后端撤销修剪失败，已还原到加载时的原始树: ${errMsg(e)}`, 'warning')
      }
    }
    if (ctx.originalNewick.value) {
      ctx.loadNewickIntoViewer(ctx.originalNewick.value, ctx.currentJob.value)
      ctx.notify('已还原原始进化树', 'info')
    }
  }

  return {
    rerootMidpoint,
    rerootOutgroup,
    pruneNode,
    restorePrunedTree,
  }
}
