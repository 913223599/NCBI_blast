import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

const apiGetMock = vi.fn()
const apiPostMock = vi.fn()
const wsListeners: Array<(eventType: string, data: unknown) => void> = []

vi.mock('../../bridge/electron-bridge', () => ({
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
}))

vi.mock('../../bridge/httpClient', () => ({
  apiGet: (...args: unknown[]) => apiGetMock(...args),
  apiPost: (...args: unknown[]) => apiPostMock(...args),
}))

vi.mock('../../bridge/wsClient', () => ({
  onEvent: (handler: (eventType: string, data: unknown) => void) => {
    wsListeners.push(handler)
    return () => {
      const idx = wsListeners.indexOf(handler)
      if (idx >= 0) wsListeners.splice(idx, 1)
    }
  },
}))

vi.mock('../../bridge', () => ({
  getBridge: () => ({
    get_ui_translations: vi.fn((cb: (s: string) => void) => cb('{}')),
    sync_event: { connect: vi.fn() },
  }),
  onEvent: () => () => {},
}))

import { routes } from '../index'
import { WORKFLOW_ROUTE_MAP } from '../../stores/workflowBus'
import { useTaskCenterStore } from '../../stores/taskCenter'
import { useBlastStore } from '../../stores/blast'
import { useAppStore } from '../../stores/app'
import AnalysisView from '../../views/AnalysisView.vue'
import FigureStudioView from '../../views/FigureStudioView.vue'
import OtherToolsView from '../../views/OtherToolsView.vue'
import AppSidebar from '../../components/layout/AppSidebar.vue'
import AppHeader from '../../components/layout/AppHeader.vue'
import CommandPaletteDialog from '../../components/common/CommandPaletteDialog.vue'
import TaskCenterDrawer from '../../components/common/TaskCenterDrawer.vue'

function emitWs(eventType: string, data: unknown): void {
  for (const listener of [...wsListeners]) {
    listener(eventType, data)
  }
}

describe('Phase 3 Wave 3B 嵌套路由、科研阶段导航、枢纽收敛与任务中心测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiGetMock.mockReset()
    apiPostMock.mockReset()
    wsListeners.length = 0
    apiGetMock.mockResolvedValue({ status: 'ok' })
    apiPostMock.mockResolvedValue({ success: true })
  })

  it('1. 正式路由表应覆盖全部科研阶段与二级子路由、对齐 WORKFLOW_ROUTE_MAP 并无损重定向历史路径', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })

    // 校验 WORKFLOW_ROUTE_MAP 全量 15 个目标路由均可正确解析
    for (const targetPath of Object.values(WORKFLOW_ROUTE_MAP)) {
      const resolved = router.resolve(targetPath)
      expect(resolved.matched.length).toBeGreaterThan(0)
      expect(resolved.path).toBe(targetPath)
    }

    // 校验关键阶段 meta 与 hubTool
    expect(router.resolve('/').meta.stage).toBe('工作台')
    expect(router.resolve('/sequence/blast').meta.stage).toBe('序列与比对')
    expect(router.resolve('/sequence/sanger').meta).toMatchObject({
      stage: '序列与比对',
      hubTool: 'sanger_trace',
    })
    expect(router.resolve('/genome/annotation').meta).toMatchObject({
      stage: '基因组与注释',
      hubTool: 'annotation',
    })
    expect(router.resolve('/genome/phage-discovery').meta).toMatchObject({
      stage: '基因组与注释',
      hubTool: 'phage_discovery',
    })
    expect(router.resolve('/genome/phage-structure').meta).toMatchObject({
      stage: '基因组与注释',
      hubTool: 'phage_structure',
    })
    expect(router.resolve('/genome/viewer').meta).toMatchObject({
      stage: '基因组与注释',
      hubTool: 'viewer',
    })
    expect(router.resolve('/comparative/synteny').meta).toMatchObject({
      stage: '比较与进化',
      hubTool: 'synteny',
    })
    expect(router.resolve('/comparative/pan-genomics').meta).toMatchObject({
      stage: '比较与进化',
      hubTool: 'pan_genomics',
    })
    expect(router.resolve('/comparative/phylo').meta.stage).toBe('比较与进化')
    expect(router.resolve('/studio/viridic').meta).toMatchObject({
      stage: '科研绘图工坊',
      hubTool: 'viridic_heatmap',
    })
    expect(router.resolve('/studio/phylo-tree').meta.hubTool).toBe('phylo_tree')
    expect(router.resolve('/studio/genome-map').meta.hubTool).toBe('genome_map')
    expect(router.resolve('/studio/synteny').meta.hubTool).toBe('synteny_ribbon')
    expect(router.resolve('/studio/diversity').meta.hubTool).toBe('diversity_window')
    expect(router.resolve('/studio/gene-network').meta.hubTool).toBe('gene_network')
    expect(router.resolve('/studio/gene-abundance').meta.hubTool).toBe('gene_abundance')
    expect(router.resolve('/studio/host-matrix').meta.hubTool).toBe('host_matrix')
    expect(router.resolve('/automation/mail').meta).toMatchObject({
      stage: '自动化流水线',
      hubTool: 'mail_pipeline',
    })
    expect(router.resolve('/automation/sangon-16s').meta).toMatchObject({
      stage: '自动化流水线',
      hubTool: 'sangon_16s',
    })

    // 校验历史路径无损 redirect
    await router.push('/blast')
    expect(router.currentRoute.value.path).toBe('/sequence/blast')

    await router.push('/assembly')
    expect(router.currentRoute.value.path).toBe('/genome/assembly')

    await router.push('/tree')
    expect(router.currentRoute.value.path).toBe('/comparative/phylo')

    await router.push('/other-tools')
    expect(router.currentRoute.value.path).toBe('/automation')

    // 校验 /analysis?tool=... 查询参数直达兼容
    await router.push('/analysis?tool=phage_discovery')
    expect(router.currentRoute.value.path).toBe('/analysis')
    expect(router.currentRoute.value.query.tool).toBe('phage_discovery')
  }, 15000)

  it('2. 三个 Hub 视图应双向同步路由与 activeTool、激活态展示瘦身操作栏且支持无路由回退', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })

    // AnalysisView 路由直达 + 卡片跳转 + 返回枢纽 + 瘦身栏
    await router.push('/genome/annotation')
    await router.isReady()
    const analysisW = mount(AnalysisView, {
      global: {
        plugins: [router],
        stubs: {
          AnnotationModule: { template: '<div data-testid="anno-mod">Anno</div>' },
          PhageDiscoveryModule: { template: '<div data-testid="phage-mod">Phage</div>' },
          PhageStructureModule: true,
          PanGenomicsModule: true,
          SyntenyModule: true,
          GenomeViewerModule: true,
          SangerTraceModule: true,
        },
      },
    })
    await flushPromises()
    expect(analysisW.find('[data-testid="anno-mod"]').exists()).toBe(true)
    expect(analysisW.find('.hub-header.compact').exists()).toBe(true)
    expect(analysisW.find('.hub-header h1').exists()).toBe(false)

    await analysisW.find('button[class*="back"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/analysis')
    expect(analysisW.findAll('button.tool-card')).toHaveLength(7)

    await analysisW.findAll('button.tool-card')[2]!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/genome/phage-discovery')
    expect(analysisW.find('[data-testid="phage-mod"]').exists()).toBe(true)

    // ?tool= 查询参数同步
    await router.push('/analysis?tool=sanger_trace')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/analysis')
    expect(analysisW.find('.compact-tool-title').text()).toContain('Sanger')

    // FigureStudioView 路由同步 + citations-btn 保持存在
    await router.push('/studio/viridic')
    const studioW = mount(FigureStudioView, {
      global: {
        plugins: [router],
        stubs: {
          ViridicHeatmapTool: { template: '<div data-testid="viridic-mod">Viridic</div>' },
          PhyloWorkbench: true,
          GenomeMapTool: true,
          SyntenyRibbonTool: true,
          DiversityWindowTool: true,
          GeneNetworkTool: true,
          HostMatrixTool: true,
          CitationsDialog: true,
        },
      },
    })
    await flushPromises()
    expect(studioW.find('[data-testid="viridic-mod"]').exists()).toBe(true)
    expect(studioW.find('button.citations-btn').exists()).toBe(true)
    expect(studioW.find('button[class*="back"]').exists()).toBe(true)

    await studioW.find('button[class*="back"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/studio')
    expect(studioW.findAll('button.tool-card')).toHaveLength(8)

    // OtherToolsView 路由同步与 tab 切换
    await router.push('/automation/mail')
    const otherW = mount(OtherToolsView, {
      global: {
        plugins: [router],
        stubs: {
          MailAutoPipelineModule: { template: '<div data-testid="mail-mod">Mail</div>' },
          Sangon16SPipelineModule: { template: '<div data-testid="sangon-mod">Sangon</div>' },
        },
      },
    })
    await flushPromises()
    expect(otherW.find('[data-testid="mail-mod"]').exists()).toBe(true)
    await otherW.findAll('button.switch-tab')[1]!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/automation/sangon-16s')
    expect(otherW.find('[data-testid="sangon-mod"]').exists()).toBe(true)

    // 无 vue-router 环境的本地回退
    const localStudio = mount(FigureStudioView, {
      global: {
        stubs: {
          ViridicHeatmapTool: { template: '<div data-testid="local-viridic">Viridic</div>' },
          CitationsDialog: true,
        },
      },
    })
    await localStudio.findAll('button.tool-card')[1]!.trigger('click')
    await flushPromises()
    expect(localStudio.find('[data-testid="local-viridic"]').exists()).toBe(true)
    await localStudio.find('button[class*="back"]').trigger('click')
    expect(localStudio.findAll('button.tool-card')).toHaveLength(8)
  })

  it('3. AppSidebar 保持 9 个顶级 nav-item 按阶段分组、兼容新旧路由激活并支持窄屏自动折叠', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })
    await router.push('/sequence/sanger')
    await router.isReady()

    let changeHandler: ((ev: MediaQueryListEvent) => void) | null = null
    const originalMatchMedia = window.matchMedia
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        addEventListener: (_evt: string, cb: (ev: MediaQueryListEvent) => void) => {
          changeHandler = cb
        },
        removeEventListener: vi.fn(),
      })),
    })

    try {
      const sidebarW = mount(AppSidebar, {
        global: { plugins: [router] },
      })
      await flushPromises()

      expect(sidebarW.findAll('button.nav-item')).toHaveLength(9)
      expect(sidebarW.findAll('.nav-category')).toHaveLength(4)

      // /sequence/sanger 应激活组装分析主项
      const activeForSanger = sidebarW.find('button.nav-item.active')
      expect(activeForSanger.exists()).toBe(true)
      expect(activeForSanger.attributes('aria-current')).toBe('page')
      expect(activeForSanger.text()).toContain('组装分析')

      // /studio/viridic 应激活科研绘图工坊
      await router.push('/studio/viridic')
      await flushPromises()
      expect(sidebarW.find('button.nav-item.active').text()).toContain('科研绘图工坊')

      // /automation/sangon-16s 应激活自动化流水线
      await router.push('/automation/sangon-16s')
      await flushPromises()
      expect(sidebarW.find('button.nav-item.active').text()).toContain('自动化流水线')

      // 窄屏自动折叠
      const toggleBtn = sidebarW.find('button.toggle-btn')
      expect(toggleBtn.attributes('aria-expanded')).toBe('true')
      changeHandler?.({ matches: true } as MediaQueryListEvent)
      await flushPromises()
      expect(toggleBtn.attributes('aria-expanded')).toBe('false')
      changeHandler?.({ matches: false } as MediaQueryListEvent)
      await flushPromises()
      expect(toggleBtn.attributes('aria-expanded')).toBe('true')
    } finally {
      Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        writable: true,
        value: originalMatchMedia,
      })
    }
  })

  it('4. AppHeader 语义面包屑、TaskCenterDrawer 交互与 CommandPaletteDialog 全量聚合检索', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes,
    })
    await router.push('/genome/annotation')
    await router.isReady()

    const appStore = useAppStore()
    appStore.setLocale('zh_CN')

    const blastStore = useBlastStore()
    blastStore.addTask({
      taskId: 'b_101',
      fileName: 'phage_16s.fasta',
      status: 'running',
      progress: 40,
      startTime: '2026-11-30T10:00:00Z',
    })

    const taskCenter = useTaskCenterStore()
    await taskCenter.init()
    emitWs('assembly_queue_status', {
      running_tasks: [{ id: 'asm_99', name: 'Ecoli_SPAdes', status: 'running', progress: 65, last_step: '纠错拼接' }],
      waiting_tasks: [],
    })
    emitWs('annotation_completed', { task_id: 'ann_done' })

    const headerW = mount(AppHeader, {
      global: {
        plugins: [router],
        stubs: {
          CommandPaletteDialog: true,
          CitationsDialog: true,
        },
      },
    })
    await flushPromises()

    expect(headerW.find('.crumb-home').exists()).toBe(true)
    expect(headerW.find('.crumb-stage').text()).toBe('基因组与注释')
    expect(headerW.find('.page-title').text()).toContain('全基因组结构与功能注释')

    // 当 stage 与 title 同名时（如 /studio），不应重复渲染面包屑阶段
    await router.push('/studio')
    await flushPromises()
    expect(headerW.find('.crumb-stage').exists()).toBe(false)
    expect(headerW.find('.page-title').text()).toContain('科研绘图工坊')
    await router.push('/genome/annotation')
    await flushPromises()

    const tcBtn = headerW.find('button.task-center-btn')
    expect(tcBtn.exists()).toBe(true)
    expect(tcBtn.find('.task-count-badge').text()).toBe('2')

    await tcBtn.trigger('click')
    expect(taskCenter.drawerOpen).toBe(true)

    const drawerW = mount(TaskCenterDrawer, {
      global: { plugins: [router] },
    })
    await flushPromises()

    expect(drawerW.findAll('.task-card')).toHaveLength(3)
    for (const btn of drawerW.findAll('button')) {
      expect(btn.attributes('type')).toBe('button')
    }

    // 按引擎过滤 assembly
    const asmChip = drawerW.findAll('button.filter-chip').find((b) => b.text().includes('基因组拼接'))
    expect(asmChip).toBeDefined()
    await asmChip!.trigger('click')
    expect(drawerW.findAll('.task-card')).toHaveLength(1)
    expect(drawerW.text()).toContain('Ecoli_SPAdes')

    // 一键取消任务
    await drawerW.find('button.task-cancel-btn').trigger('click')
    await flushPromises()
    expect(apiPostMock).toHaveBeenCalledWith('/api/assembly/stop/asm_99')

    // 切回全部并清空已完成条目
    await drawerW.findAll('button.filter-chip')[0]!.trigger('click')
    const clearBtn = drawerW.findAll('button.drawer-action-btn').find((b) => b.text().includes('清空已完成'))
    await clearBtn!.trigger('click')
    expect(drawerW.findAll('.task-card')).toHaveLength(1)

    // 一键跳转对应工作台并关闭抽屉（目标路由为懒加载，并发测试下等待跳转完成）
    await drawerW.find('button.task-goto-btn').trigger('click')
    await vi.waitFor(() => {
      expect(router.currentRoute.value.path).toBe('/sequence/blast')
    }, { timeout: 10000 })
    expect(taskCenter.drawerOpen).toBe(false)

    // CommandPaletteDialog 聚合 15 个二级子工具与活跃任务
    const paletteW = mount(CommandPaletteDialog, {
      props: { open: true },
    })
    await flushPromises()
    const input = paletteW.find('input.palette-input')

    await input.setValue('VIRIDIC')
    expect(paletteW.findAll('button.palette-item').length).toBeGreaterThanOrEqual(1)
    await paletteW.findAll('button.palette-item')[0]!.trigger('click')
    expect(paletteW.emitted('navigate')?.[0]?.[0]).toBe('/studio/viridic')

    await input.setValue('phage_16s.fasta')
    expect(paletteW.findAll('button.palette-item')).toHaveLength(1)
    await paletteW.findAll('button.palette-item')[0]!.trigger('click')
    expect(paletteW.emitted('navigate')?.[1]?.[0]).toBe('/sequence/blast')

    headerW.unmount()
    drawerW.unmount()
    paletteW.unmount()
  }, 15000)
})
