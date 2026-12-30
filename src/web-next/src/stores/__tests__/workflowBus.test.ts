import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import {
  useWorkflowBusStore,
  getRecommendedTargets,
  WORKFLOW_ROUTE_MAP,
  type ArtifactKind,
  type WorkflowTargetModule,
} from '../workflowBus'
import { useAppStore } from '../app'
import SendToMenu from '../../components/common/SendToMenu.vue'
import { recordSampleAnalysisLink, resetAnalysisLinkRecorderCache } from '../../utils/analysisLinkRecorder'

const apiPostMock = vi.fn()

vi.mock('../../bridge/httpClient', () => ({
  apiPost: (...args: unknown[]) => apiPostMock(...args),
}))

vi.mock('../../bridge', () => ({
  getBridge: () => ({
    get_ui_translations: vi.fn((cb: (s: string) => void) => cb('{}')),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: () => () => {},
}))

describe('workflowBus 全局跨模块流转总线测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiPostMock.mockReset()
    resetAnalysisLinkRecorderCache()
  })

  it('路由映射表应覆盖全部 15 个目标模块并对齐 Wave 3B 新路由', () => {
    const expectedRoutes: Record<WorkflowTargetModule, string> = {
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

    expect(WORKFLOW_ROUTE_MAP).toEqual(expectedRoutes)
  })

  it('dispatchTo 应自动生成 id/createdAt、存入 pendingByTarget 并支持单次 consume', () => {
    const bus = useWorkflowBusStore()
    const pushMock = vi.fn().mockResolvedValue(undefined)
    bus.registerRouter({ push: pushMock })

    const dispatched = bus.dispatchTo('annotation', {
      kind: 'fasta',
      label: 'Phage_X_contigs.fasta',
      sourceModule: 'assembly',
      sourceTaskId: 'asm_001',
      sampleId: 'SAMPLE_101',
      filePath: 'data/assembly/asm_001/contigs.fasta',
    })

    expect(dispatched.id).toBeTruthy()
    expect(dispatched.createdAt).toBeTruthy()
    expect(dispatched.kind).toBe('fasta')
    expect(dispatched.label).toBe('Phage_X_contigs.fasta')
    expect(pushMock).toHaveBeenCalledWith('/genome/annotation')
    expect(bus.recentTransfers).toHaveLength(1)
    expect(bus.recentTransfers[0]?.target).toBe('annotation')

    // peek 不消费
    expect(bus.peek('annotation')?.id).toBe(dispatched.id)
    expect(bus.peek('annotation')?.id).toBe(dispatched.id)

    // consume 单次消费后立即清空，防 KeepAlive 重复覆盖
    const consumed = bus.consume('annotation')
    expect(consumed?.id).toBe(dispatched.id)
    expect(bus.peek('annotation')).toBeNull()
    expect(bus.consume('annotation')).toBeNull()
  })

  it('无 router 挂载或 navigate=false 时绝不抛错', () => {
    const bus = useWorkflowBusStore()
    const pushMock = vi.fn()

    // 未挂载 router 时调用 dispatchTo
    expect(() => {
      bus.dispatchTo('viewer', {
        kind: 'gbk',
        label: 'test.gbk',
        sourceModule: 'annotation',
        gbkPath: 'data/test.gbk',
      })
    }).not.toThrow()
    expect(bus.peek('viewer')?.label).toBe('test.gbk')

    // navigate=false 时不调用 router.push
    bus.registerRouter({ push: pushMock })
    bus.dispatchTo(
      'phylo',
      {
        kind: 'newick',
        label: 'tree.nwk',
        sourceModule: 'phylo',
        newickText: '(A:0.1,B:0.2);',
      },
      { navigate: false }
    )
    expect(pushMock).not.toHaveBeenCalled()

    // router.push 返回 rejected promise 时也不向外抛错
    const failingRouter = { push: vi.fn().mockRejectedValue(new Error('nav aborted')) }
    bus.registerRouter(failingRouter)
    expect(() => {
      bus.dispatchTo('blast', {
        kind: 'fasta',
        label: 'query.fasta',
        sourceModule: 'viewer',
        sequenceText: '>seq1\nATCG',
      })
    }).not.toThrow()
  })

  it('recentTransfers 上限 20 条，且 clearTarget / clearAll 行为正确', () => {
    const bus = useWorkflowBusStore()
    for (let i = 1; i <= 25; i++) {
      bus.dispatchTo(
        'blast',
        {
          kind: 'fasta',
          label: `seq_${i}.fasta`,
          sourceModule: 'assembly',
        },
        { navigate: false }
      )
    }

    expect(bus.recentTransfers).toHaveLength(20)
    expect(bus.recentTransfers[0]?.artifact.label).toBe('seq_25.fasta')
    expect(bus.recentTransfers[19]?.artifact.label).toBe('seq_6.fasta')

    bus.dispatchTo(
      'strain',
      {
        kind: 'sample_ids',
        label: 'Selected Strains',
        sourceModule: 'pan_genomics',
        sampleIds: ['S1', 'S2'],
      },
      { navigate: false }
    )
    expect(bus.peek('strain')).not.toBeNull()
    bus.clearTarget('strain')
    expect(bus.peek('strain')).toBeNull()
    expect(bus.peek('blast')).not.toBeNull()

    bus.clearAll()
    expect(bus.peek('blast')).toBeNull()
    expect(bus.recentTransfers).toHaveLength(0)
  })

  it('getRecommendedTargets 应为全部 8 种产物类型提供有效目标模块列表', () => {
    const kinds: ArtifactKind[] = [
      'fasta',
      'gbk',
      'gff3',
      'newick',
      'tsv',
      'host_matrix',
      'sample_ids',
      'contig_subset',
    ]

    for (const kind of kinds) {
      const targets = getRecommendedTargets(kind)
      expect(targets.length).toBeGreaterThan(0)
      for (const target of targets) {
        expect(WORKFLOW_ROUTE_MAP[target]).toBeTruthy()
      }
    }
  })
})

describe('analysisLinkRecorder 分析关联记录器测试', () => {
  beforeEach(() => {
    apiPostMock.mockReset()
    resetAnalysisLinkRecorderCache()
  })

  it('无 sampleId 时不应发起网络请求', async () => {
    const ok = await recordSampleAnalysisLink({
      module: 'annotation',
      taskId: 'ann_1',
    })
    expect(ok).toBe(false)
    expect(apiPostMock).not.toHaveBeenCalled()
  })

  it('存在 sampleId 时应幂等写入 /api/strain/links 并在失败时不抛出异常', async () => {
    apiPostMock.mockResolvedValue({ success: true })

    const first = await recordSampleAnalysisLink({
      sampleId: 'SAMPLE_01',
      module: 'annotation',
      taskId: 'ann_01',
      taskName: 'E. coli annotation',
      status: 'completed',
    })
    const duplicate = await recordSampleAnalysisLink({
      sampleId: 'SAMPLE_01',
      module: 'annotation',
      taskId: 'ann_01',
      taskName: 'E. coli annotation',
      status: 'completed',
    })

    expect(first).toBe(true)
    expect(duplicate).toBe(true)
    expect(apiPostMock).toHaveBeenCalledTimes(1)
    expect(apiPostMock).toHaveBeenCalledWith('/api/strain/links', {
      sample_id: 'SAMPLE_01',
      module: 'annotation',
      task_id: 'ann_01',
      task_name: 'E. coli annotation',
      status: 'completed',
      result_path: '',
      metadata: {},
    })

    // 失败场景不抛异常，且允许后续重试
    apiPostMock.mockRejectedValueOnce(new Error('network error'))
    const failed = await recordSampleAnalysisLink({
      sampleId: 'SAMPLE_02',
      module: 'phage_discovery',
      taskId: 'pd_02',
    })
    expect(failed).toBe(false)

    apiPostMock.mockResolvedValueOnce({ success: true })
    const retried = await recordSampleAnalysisLink({
      sampleId: 'SAMPLE_02',
      module: 'phage_discovery',
      taskId: 'pd_02',
    })
    expect(retried).toBe(true)
  })
})

describe('SendToMenu 统一流转菜单组件测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('所有按钮均带 type="button"，支持推荐目标派发、通知与 Escape/外部点击关闭', async () => {
    const bus = useWorkflowBusStore()
    const appStore = useAppStore()
    const pushMock = vi.fn().mockResolvedValue(undefined)
    bus.registerRouter({ push: pushMock })

    const wrapper = mount(SendToMenu, {
      attachTo: document.body,
      props: {
        artifact: {
          kind: 'gbk',
          label: 'Phage_A.gbk',
          sourceModule: 'annotation',
          gbkPath: 'data/Phage_A.gbk',
        },
        targets: ['viewer', 'studio_genome_map'],
      },
    })

    const trigger = wrapper.find('button.send-to-trigger')
    expect(trigger.exists()).toBe(true)
    expect(trigger.attributes('type')).toBe('button')

    await trigger.trigger('click')
    const items = wrapper.findAll('button.send-to-item')
    expect(items).toHaveLength(2)
    for (const btn of items) {
      expect(btn.attributes('type')).toBe('button')
    }

    // Escape 关闭菜单
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.send-to-popover').exists()).toBe(false)

    // 再次打开后点击外部区域关闭
    await trigger.trigger('click')
    expect(wrapper.find('.send-to-popover').exists()).toBe(true)
    document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.send-to-popover').exists()).toBe(false)

    // 再次打开并点击目标工作台
    await trigger.trigger('click')
    await wrapper.findAll('button.send-to-item')[0]!.trigger('click')

    expect(wrapper.find('.send-to-popover').exists()).toBe(false)
    expect(bus.peek('viewer')?.label).toBe('Phage_A.gbk')
    expect(pushMock).toHaveBeenCalledWith('/genome/viewer')
    expect(appStore.notifications.length).toBeGreaterThan(0)
    expect(appStore.notifications[0]?.message).toContain('Phage_A.gbk')

    wrapper.unmount()
  })
})

