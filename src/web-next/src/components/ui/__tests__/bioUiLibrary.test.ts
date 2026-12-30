import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import {
  BioAlertBanner,
  BioCard,
  BioDialog,
  BioDrawer,
  BioEmptyState,
  BioMetricStrip,
  BioPagination,
  BioStatusBadge,
  BioTabs,
} from '../index'

describe('BioUI 基础原语组件库 (components/ui)', () => {
  it('BioStatusBadge 应按状态映射默认中文标签、语义类名与运行脉冲点', () => {
    const ok = mount(BioStatusBadge, { props: { status: 'completed' } })
    expect(ok.text()).toContain('已完成')
    expect(ok.classes()).toContain('tone-completed')
    expect(ok.find('.bio-status-dot').exists()).toBe(false)

    const run = mount(BioStatusBadge, { props: { status: 'running', label: '运行中 64%' } })
    expect(run.text()).toContain('运行中 64%')
    expect(run.classes()).toContain('tone-running')
    expect(run.find('.bio-status-dot').exists()).toBe(true)

    const paused = mount(BioStatusBadge, { props: { status: 'paused' } })
    expect(paused.text()).toContain('已挂起')
    expect(paused.classes()).toContain('tone-paused')
  })

  it('BioEmptyState 应渲染标题、说明及操作插槽，支持 compact 紧凑态', () => {
    const wrapper = mount(BioEmptyState, {
      props: {
        title: '暂无分析记录',
        description: '请在右侧新建任务开始分析',
        compact: true,
        icon: 'history',
      },
      slots: {
        actions: '<button type="button" class="test-act">立即新建</button>',
      },
    })
    expect(wrapper.classes()).toContain('is-compact')
    expect(wrapper.text()).toContain('暂无分析记录')
    expect(wrapper.text()).toContain('请在右侧新建任务开始分析')
    expect(wrapper.find('.test-act').exists()).toBe(true)
  })

  it('BioMetricStrip 应渲染多列指标卡并支持可点击项派发 select 事件', async () => {
    const wrapper = mount(BioMetricStrip, {
      props: {
        columns: 3,
        items: [
          { key: 'blocks', label: '共线性区块', value: 12, sub: '正向 10', tone: 'blue', clickable: true },
          { key: 'inv', label: '倒位区块', value: 2, tone: 'red' },
          { key: 'ani', label: '平均一致度', value: '97.2%', tone: 'teal' },
        ],
      },
    })
    const cards = wrapper.findAll('.bio-metric-card')
    expect(cards).toHaveLength(3)
    expect(cards[0]!.element.tagName).toBe('BUTTON')
    expect(cards[0]!.attributes('type')).toBe('button')
    await cards[0]!.trigger('click')
    expect(wrapper.emitted('select')?.[0]?.[0]).toMatchObject({ key: 'blocks', value: 12 })
  })

  it('BioTabs 应遵循 WAI-ARIA tablist 规范并使用 type="button" 切换选项卡', async () => {
    const wrapper = mount(BioTabs, {
      props: {
        modelValue: 'linear',
        ariaLabel: '视图切换',
        items: [
          { value: 'linear', label: '线性图', count: 3, testId: 'tab-linear' },
          { value: 'dotplot', label: '点阵图', testId: 'tab-dotplot' },
        ],
      },
    })
    const tablist = wrapper.find('[role="tablist"]')
    expect(tablist.attributes('aria-label')).toBe('视图切换')
    const linear = wrapper.find('[data-testid="tab-linear"]')
    const dotplot = wrapper.find('[data-testid="tab-dotplot"]')
    expect(linear.attributes('type')).toBe('button')
    expect(linear.attributes('aria-selected')).toBe('true')
    expect(dotplot.attributes('aria-selected')).toBe('false')

    await dotplot.trigger('click')
    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual(['dotplot'])
  })

  it('BioDialog 应使用原生 <dialog> 且严禁冗余 role/aria-modal，支持打开关闭同步', async () => {
    const wrapper = mount(BioDialog, {
      props: {
        open: true,
        title: '测试原生弹窗',
        subtitle: '副标题提示',
        dialogTestId: 'unit-bio-dialog',
        closeTestId: 'unit-bio-dialog-close',
      },
      slots: {
        default: '<p class="dlg-body-text">正文内容</p>',
        footer: '<button type="button" class="dlg-ok">确认</button>',
      },
    })
    await flushPromises()

    const dlg = wrapper.find('dialog[data-testid="unit-bio-dialog"]')
    expect(dlg.exists()).toBe(true)
    expect(dlg.attributes('role')).toBeUndefined()
    expect(dlg.attributes('aria-modal')).toBeUndefined()
    expect(dlg.attributes('aria-labelledby')).toBeTruthy()
    expect(wrapper.find('.dlg-body-text').text()).toBe('正文内容')
    expect(wrapper.find('.dlg-ok').exists()).toBe(true)

    const closeBtn = wrapper.find('[data-testid="unit-bio-dialog-close"]')
    expect(closeBtn.attributes('type')).toBe('button')
    await closeBtn.trigger('click')
    expect(wrapper.emitted('close')).toBeTruthy()
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false])
  })

  it('BioDrawer 应支持左右滑出、Esc/遮罩/按钮关闭并渲染头部与底部插槽', async () => {
    const wrapper = mount(BioDrawer, {
      props: {
        open: true,
        title: '历史任务抽屉',
        subtitle: '共 3 条记录',
        side: 'right',
        drawerTestId: 'unit-bio-drawer',
        closeTestId: 'unit-bio-drawer-close',
      },
      slots: {
        default: '<div class="drw-body">抽屉正文</div>',
        footer: '<button type="button" class="drw-ft">刷新</button>',
      },
    })
    const drawer = wrapper.find('[data-testid="unit-bio-drawer"]')
    expect(drawer.exists()).toBe(true)
    expect(drawer.classes()).toContain('side-right')
    expect(wrapper.find('.drw-body').text()).toBe('抽屉正文')
    expect(wrapper.find('.drw-ft').exists()).toBe(true)

    await wrapper.find('[data-testid="unit-bio-drawer-close"]').trigger('click')
    expect(wrapper.emitted('close')).toBeTruthy()
    expect(wrapper.emitted('update:open')?.[0]).toEqual([false])
  })

  it('BioAlertBanner 应根据 tone 渲染正确 ARIA 角色并支持关闭回调', async () => {
    const errWrap = mount(BioAlertBanner, {
      props: { tone: 'error', title: '执行失败', message: '缺少依赖库', dismissible: true },
    })
    expect(errWrap.attributes('role')).toBe('alert')
    expect(errWrap.text()).toContain('执行失败')
    expect(errWrap.text()).toContain('缺少依赖库')
    await errWrap.find('.bio-alert-close').trigger('click')
    expect(errWrap.emitted('dismiss')).toBeTruthy()

    const infoWrap = mount(BioAlertBanner, {
      props: { tone: 'info', message: '已自动预填参数' },
    })
    expect(infoWrap.attributes('role')).toBe('status')
  })

  it('BioCard 应支持标题、副标题、操作插槽及折叠展开切换', async () => {
    const wrapper = mount(BioCard, {
      props: {
        title: '高级参数配置',
        subtitle: '可选覆盖阈值',
        collapsible: true,
        defaultCollapsed: true,
      },
      slots: {
        default: '<div class="card-inner">内部字段</div>',
      },
    })
    expect(wrapper.find('.card-inner').exists()).toBe(false)
    const toggle = wrapper.find('.bio-card-toggle')
    expect(toggle.attributes('type')).toBe('button')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    await toggle.trigger('click')
    expect(wrapper.find('.card-inner').exists()).toBe(true)
    expect(toggle.attributes('aria-expanded')).toBe('true')
  })

  it('BioPagination 应支持页码切换、每页条数切换与全部显示模式', async () => {
    const wrapper = mount(BioPagination, {
      props: {
        total: 120,
        page: 2,
        pageSize: 20,
        pageSizeOptions: [20, 50, -1],
        prevTestId: 'unit-pg-prev',
        nextTestId: 'unit-pg-next',
      },
    })
    expect(wrapper.text()).toContain('120')
    expect(wrapper.text()).toContain('2 / 6')
    await wrapper.find('[data-testid="unit-pg-next"]').trigger('click')
    expect(wrapper.emitted('update:page')?.[0]).toEqual([3])

    const sel = wrapper.find('select.bio-pg-select')
    await sel.setValue('50')
    expect(wrapper.emitted('update:pageSize')?.[0]).toEqual([50])
    expect(wrapper.emitted('update:page')?.[1]).toEqual([1])
  })

  it('架构守卫：components/ui 与 components/workbench 全部组件必须经 index.ts 注册导出，且全仓无冗余原生 dialog ARIA', async () => {
    const fs = await import('node:fs')
    const path = await import('node:path')
    const uiDir = path.resolve(__dirname, '..')
    const wbDir = path.resolve(__dirname, '../../workbench')
    const uiIndex = fs.readFileSync(path.join(uiDir, 'index.ts'), 'utf-8')
    const wbIndex = fs.readFileSync(path.join(wbDir, 'index.ts'), 'utf-8')

    for (const file of fs.readdirSync(uiDir)) {
      if (file.endsWith('.vue')) {
        expect(uiIndex).toContain(file)
      }
    }
    for (const file of fs.readdirSync(wbDir)) {
      if (file.endsWith('.vue')) {
        expect(wbIndex).toContain(file)
      }
    }

    // 校验全仓：
    // 1. 原生 <dialog> 不含冗余 role="dialog" 或 aria-modal；
    // 2. 模板中无伪弹窗 role="dialog" / aria-modal；
    // 3. 禁止新增手写 modal-backdrop / modal-overlay / drawer-overlay / drawer-backdrop（唯一白名单：embedded 双态 DiversityAnalysisModal）；
    // 4. Vue SFC 与外部 CSS 禁重复声明任何 @keyframes *spin*（统一复用 global.css 的 bio-spin）；
    // 5. 模板禁残留手写 dr-banner，非白名单禁止新增常规原生 <dialog> 标签（须复用 BioDialog）。
    const srcRoot = path.resolve(__dirname, '../../..')
    const dialogTagRe = /<dialog\b[^>]*>/g
    const pseudoDialogRe = /<(?!dialog\b)[a-zA-Z0-9-]+\b[^>]*\b(?:role\s*=\s*["']dialog["']|aria-modal\s*=)[^>]*>/g
    const handOverlayRe = /<div\b[^>]*class\s*=\s*["'](?:[^"']*\s)?(?:modal-backdrop|modal-overlay|drawer-overlay|drawer-backdrop)(?:\s[^"']*)?["'][^>]*>/g
    const dupSpinRe = /@keyframes\s+[\w-]*spin[\w-]*/
    const drBannerRe = /\bdr-banner\b/
    const deadCssOverlayRe = /\.(?:modal-backdrop|modal-overlay|drawer-overlay|drawer-backdrop|order-overlay|group-modal-backdrop|wb-dialog-overlay)\s*\{/
    const sharedLayerPrefixes = [
      'components/ui/',
      'components/workbench/',
      'components/common/',
      'components/bio/',
      'components/layout/',
    ]
    const hexColorRe = /#[0-9a-fA-F]{3,8}\b/
    const rawZIndexRe = /z-index\s*:\s*\d+/
    const overlayAllowlist = new Set(['components/blast/DiversityAnalysisModal.vue'])
    const cssOverlayAllowlist = new Set(['components/blast/diversity/styles/shell.css'])
    const rawDialogAllowlist = new Set([
      'components/ui/BioDialog.vue',
      'components/common/AppConfirmDialog.vue',
      'components/common/CommandPaletteDialog.vue',
    ])

    const violations: string[] = []
    const pseudoViolations: string[] = []
    const overlayViolations: string[] = []
    const spinViolations: string[] = []
    const deadCssOverlayViolations: string[] = []
    const drBannerViolations: string[] = []
    const rawDialogViolations: string[] = []
    const sharedTokenViolations: string[] = []
    const walk = (dir: string) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === '__tests__' || entry.name === 'node_modules') continue
        const full = path.join(dir, entry.name)
        if (entry.isDirectory()) {
          walk(full)
          continue
        }
        const rel = path.relative(srcRoot, full).replace(/\\/g, '/')
        const isSharedLayer = sharedLayerPrefixes.some((prefix) => rel.startsWith(prefix))
        if (entry.name.endsWith('.css')) {
          if (rel === 'assets/styles/global.css') continue
          const css = fs.readFileSync(full, 'utf-8')
          if (dupSpinRe.test(css)) {
            spinViolations.push(rel)
          }
          if (!cssOverlayAllowlist.has(rel) && deadCssOverlayRe.test(css)) {
            deadCssOverlayViolations.push(rel)
          }
          if (drBannerRe.test(css)) {
            drBannerViolations.push(rel)
          }
          if (isSharedLayer && (hexColorRe.test(css) || rawZIndexRe.test(css))) {
            sharedTokenViolations.push(rel)
          }
          continue
        }
        if (!entry.name.endsWith('.vue')) continue
        const content = fs.readFileSync(full, 'utf-8')
        const tplMatch = content.match(/<template\b[^>]*>([\s\S]*?)<\/template>/)
        const tpl = tplMatch?.[1] || ''
        const styles = Array.from(content.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/g))
          .map((m) => m[1] || '')
          .join('\n')

        const matches = tpl.match(dialogTagRe) || []
        for (const tag of matches) {
          if (/\brole\s*=\s*["']dialog["']/.test(tag) || /\baria-modal\b/.test(tag)) {
            violations.push(`${rel}: ${tag}`)
          }
        }
        if (matches.length > 0 && !rawDialogAllowlist.has(rel)) {
          rawDialogViolations.push(rel)
        }
        const pseudoMatches = tpl.match(pseudoDialogRe) || []
        for (const tag of pseudoMatches) {
          pseudoViolations.push(`${rel}: ${tag}`)
        }
        if (!overlayAllowlist.has(rel)) {
          const overlayMatches = tpl.match(handOverlayRe) || []
          for (const tag of overlayMatches) {
            overlayViolations.push(`${rel}: ${tag}`)
          }
        }
        if (dupSpinRe.test(content)) {
          spinViolations.push(rel)
        }
        if (drBannerRe.test(tpl)) {
          drBannerViolations.push(rel)
        }
        if (isSharedLayer && (hexColorRe.test(styles) || rawZIndexRe.test(styles))) {
          sharedTokenViolations.push(rel)
        }
      }
    }
    walk(srcRoot)
    expect(violations).toEqual([])
    expect(pseudoViolations).toEqual([])
    expect(overlayViolations).toEqual([])
    expect(spinViolations).toEqual([])
    expect(deadCssOverlayViolations).toEqual([])
    expect(drBannerViolations).toEqual([])
    expect(rawDialogViolations).toEqual([])
    expect(sharedTokenViolations).toEqual([])
  })

  it('WorkbenchHistoryCard 底部操作区支持窄侧栏自动换行防溢出', async () => {
    const fs = await import('node:fs')
    const path = await import('node:path')
    const cardPath = path.resolve(__dirname, '../../workbench/WorkbenchHistoryCard.vue')
    const source = fs.readFileSync(cardPath, 'utf-8')
    const styleMatch = source.match(/<style\b[^>]*>([\s\S]*?)<\/style>/)
    const css = styleMatch?.[1] || ''

    const footBlock = css.match(/\.wb-hcard-foot\s*\{([^}]*)\}/)?.[1] || ''
    const actionsBlock = css.match(/\.wb-hcard-actions\s*\{([^}]*)\}/)?.[1] || ''

    expect(footBlock).toMatch(/flex-wrap\s*:\s*wrap/)
    expect(actionsBlock).toMatch(/flex-wrap\s*:\s*wrap/)
    expect(actionsBlock).toMatch(/max-width\s*:\s*100%/)
    expect(actionsBlock).not.toMatch(/flex-shrink\s*:\s*0/)
  })
})
