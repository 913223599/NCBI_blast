import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import OtherToolsView from '../../OtherToolsView.vue'
import StepPreviewAndExport from '../modules/detection_report/components/StepPreviewAndExport.vue'
import StepAiKnowledgeReview from '../modules/detection_report/components/StepAiKnowledgeReview.vue'
import StepGroupingAndReview from '../modules/detection_report/components/StepGroupingAndReview.vue'
import StepImportAndMeta from '../modules/detection_report/components/StepImportAndMeta.vue'
import StepPhotoManager from '../modules/detection_report/components/StepPhotoManager.vue'
import PathogenLibraryPanel from '../modules/detection_report/components/PathogenLibraryPanel.vue'
import { applyCopyAbove, planCopyAbove, undoCopyAbove } from '../../../utils/copyAbove'
import type { DetectionReportSnapshot } from '../modules/detection_report/detectionReportTypes'

function makeSnapshot(overrides: Partial<DetectionReportSnapshot> = {}): DetectionReportSnapshot {
  return {
    project: {
      schema: 1,
      project_id: 'a'.repeat(32),
      created: '2026-12-29T10:00:00+08:00',
      modified: '2026-12-29T10:00:00+08:00',
      source_name: 'demo.csv',
      source_sha256: '0'.repeat(64),
      meta: {
        title: '测试报告',
        report_number: 'RPT-001',
        report_date: '2026-12-29',
        collection_date: '',
        received_date: '',
        species: '鳜鱼',
        animal_category: '淡水水产',
        pond: 'A1',
        client: '',
        logistics: '',
        received: '',
        method: '16S rRNA 基因序列比对分析',
        database: 'NR',
        reviewer: '张工',
      },
      rows: [
        {
          id: 'S1-1',
          group: 'S1',
          species: '维氏气单胞菌',
          latin: 'Aeromonas veronii',
          distribution: '维氏气单胞菌(100%)',
          identity: 99.8,
          evalue: '0',
          accession: 'NR_118947.1',
          title: '',
          query: 'q1',
          tag: '重点关注',
          tag_source: '人工标注',
          note: '',
          reviewed: true,
          included: true,
          exclude_reason: '',
          flags: ['气单胞菌近缘种'],
        },
      ],
      groups: {
        S1: {
          id: 'S1',
          name: '',
          category: '鱼体表水',
          pond: 'A1',
          phase: '处理前',
          label: '',
          scope: 'include',
          confirmed: true,
          reason: '',
        },
      },
      taxon_names: {},
      genus_names: {},
      photos: [],
      report_edits: {},
      summary_manual: {},
      qc_review: '',
      qc_ack: false,
      knowledge: {
        interpretation: '重点检出解读：检出维氏气单胞菌。\n\n常见风险与影响：\n\n样本情况说明：',
        limitations: '16S 鉴定局限：16S rRNA 提供候选线索。\n\n数量与对比说明：\n\n质控情况说明：',
        recommendations: '建议优先核查：建议复核S1样本。\n\n建议补充检查：\n\n结果参考提醒：',
        references: [],
        reference_mode: 'none',
        approved: false,
        basis: '',
      },
      audit: [],
    },
    stats: {
      total: 1,
      included: 1,
      hits: 1,
      excluded: 0,
      controls: 0,
      control_hits: 0,
      sample_groups: 1,
      species: [['维氏气单胞菌', 1]],
      name_catalog: [],
      genus_names: { Aeromonas: '气单胞菌属' },
      genus: [['Aeromonas', 1]],
      species_count: 1,
      groups: [],
      reviewed: 1,
      review_flags: 1,
      pending_review: 0,
      uncertain: 0,
      identity_min: 99.8,
      identity_max: 99.8,
      warnings: [],
      knowledge_current: false,
      pathogen: {
        version: 'QCHI-PATHOGEN-2.4',
        categories: ['淡水水产', '海水水产', '家禽', '家畜', '特种养殖'],
        category: {
          value: '淡水水产',
          label: '淡水水产',
          source: '按检测对象识别',
          host: '鳜鱼',
          host_group: '鱼类',
          conflict: false,
          message: '',
        },
        rows: {},
      },
      result_summary: {
        headline: '维氏气单胞菌（S1）。',
        focus: [],
        impacts: [],
        action: '建议复核。',
        interpretation: '',
        basis_note: '',
      },
    },
    release_errors: ['请审校并确认当前数据对应的知识段落'],
    ...overrides,
  }
}

describe('Automation Pipelines & Detection Report Integration', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ projects: [], config: {}, tags: [], photo_kinds: {}, categories: [], providers: [], bridge: {} }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    )
  })

  it('renders three automation pipeline cards including detection report', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/automation', name: 'automation', component: OtherToolsView },
        { path: '/automation/mail', name: 'automation_mail', component: OtherToolsView, meta: { hubTool: 'mail_pipeline' } },
        { path: '/automation/sangon-16s', name: 'automation_sangon_16s', component: OtherToolsView, meta: { hubTool: 'sangon_16s' } },
        { path: '/automation/detection-report', name: 'automation_detection_report', component: OtherToolsView, meta: { hubTool: 'detection_report' } },
      ],
    })
    await router.push('/automation')
    await router.isReady()

    const wrapper = mount(OtherToolsView, {
      global: { plugins: [router] },
    })
    await flushPromises()
    const cards = wrapper.findAll('.tool-card')
    expect(cards.length).toBe(3)
    expect(wrapper.text()).toContain('检测报告')
    wrapper.unmount()
  })

  it('shows release gate errors and disables final export until all checks pass', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response('<!doctype html><html><body><article><h1>报告预览内容</h1></article></body></html>', {
        status: 200,
        headers: { 'Content-Type': 'text/html; charset=utf-8' },
      })
    )
    const snap = makeSnapshot({ release_errors: ['请填写审核人', '请核对参考资料'] })
    const wrapper = mount(StepPreviewAndExport, {
      props: {
        snapshot: snap,
        busy: false,
        previewUrl: '/api/other_tools/detection_report/preview/html?project_id=abc',
      },
    })
    await flushPromises()
    expect(wrapper.findAll('.gate-error-item').length).toBe(2)
    const finalDocxBtn = wrapper.find('[data-testid="export-final-docx-btn"]')
    expect((finalDocxBtn.element as HTMLButtonElement).disabled).toBe(true)
    const iframe = wrapper.find('[data-testid="report-preview-iframe"]')
    expect(iframe.exists()).toBe(true)
    expect(iframe.attributes('srcdoc')).toContain('报告预览内容')
    wrapper.unmount()

    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: '预览接口测试异常' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      })
    )
    const errWrap = mount(StepPreviewAndExport, {
      props: {
        snapshot: snap,
        busy: false,
        previewUrl: '/api/other_tools/detection_report/preview/html?project_id=abc',
      },
    })
    await flushPromises()
    expect(errWrap.find('[data-testid="preview-error-banner"]').text()).toContain('预览接口测试异常')
    errWrap.unmount()
  })

  it('switches AI channels across LLM API, Electron window, browser extension and manual paste', async () => {
    const snap = makeSnapshot()
    const wrapper = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'llm_api',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
      },
    })
    const tabs = wrapper.findAll('[data-testid^="ai-channel-"]')
    expect(tabs.length).toBe(4)
    await wrapper.find('[data-testid="ai-channel-browser_extension"]').trigger('click')
    expect(wrapper.emitted('update:aiChannel')?.[0]).toEqual(['browser_extension'])
    wrapper.unmount()
  })

  it('supports adding references and dual source verification checkboxes', async () => {
    const snap = makeSnapshot()
    if (snap.project) {
      snap.project.knowledge.reference_mode = 'cited'
      snap.project.knowledge.references = [
        { title: 'Aeromonas veronii in fish', url: 'https://example.org/ref1' },
      ]
      snap.project.knowledge.source_review = {
        basis: '',
        items: [{ source: false, supports: false }],
      }
    }
    const wrapper = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'manual',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
      },
    })
    expect(wrapper.find('[data-testid="ai-references-panel"]').exists()).toBe(true)
    await wrapper.find('[data-testid="ref-check-source-0"]').setValue(true)
    await wrapper.find('[data-testid="ref-check-supports-0"]').setValue(true)
    const buttons = wrapper.findAll('button')
    const approveBtn = buttons.find((b) => b.text().includes('通过审校并锁定版本'))
    expect(approveBtn).toBeTruthy()
    await approveBtn!.trigger('click')
    const emitted = wrapper.emitted('approve')
    expect(emitted).toBeTruthy()
    const payload = emitted![0][0] as { source_review?: { items?: Array<{ source: boolean; supports: boolean }> } }
    expect(payload.source_review?.items?.[0]).toEqual({ source: true, supports: true })
    wrapper.unmount()
  })

  it('renders unified AI gateway collaborative review panel and requires ack before uncertain resume', async () => {
    const snap = makeSnapshot()
    const wrapper = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'llm_api',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
        gatewayProviders: [
          { id: 'http_default', kind: 'http' },
          { id: 'web_deepseek', kind: 'web' },
        ],
        collabRun: {
          run_id: '12345678-abcd-ef00',
          status: 'failed',
          run: {
            id: '12345678-abcd-ef00',
            status: 'failed',
            objective: '16S 协同审校',
            steps: [
              { id: 'draft', agent_id: 'dr_drafter', status: 'succeeded' },
              { id: 'review', agent_id: 'dr_reviewer', status: 'failed', error: 'execution_uncertain' },
            ],
            recovery: {
              requires_acknowledgement: ['review'],
              completed_steps_preserved: ['draft'],
            },
          },
          parsed: null,
        },
      },
    })
    expect(wrapper.find('[data-testid="gateway-collab-panel"]').exists()).toBe(true)
    const resumeBtn = wrapper.find('[data-testid="resume-collab-btn"]')
    expect((resumeBtn.element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.find('[data-testid="collab-ack-checkbox"]').setValue(true)
    expect((resumeBtn.element as HTMLButtonElement).disabled).toBe(false)
    await resumeBtn.trigger('click')
    expect(wrapper.emitted('resume-collab')?.[0]).toEqual([true])
    wrapper.unmount()
  })

  it('supports copyAbove utility skip and undo', () => {
    const rows = [
      { id: '1', category: '鱼塘水', scope: 'include' },
      { id: '2', category: '待分类', scope: 'include' },
      { id: '3', category: '阴性对照', scope: 'control' },
      { id: '4', category: '待分类', scope: 'include' },
    ]
    const plan = planCopyAbove(rows, 3, 'category', {
      isEmpty: (v) => !String(v || '').trim() || v === '待分类',
      skipRow: (r) => r.scope === 'control',
    })
    expect(plan).not.toBeNull()
    expect(plan!.value).toBe('鱼塘水')
    const undo = applyCopyAbove(plan!, 'category')
    expect(rows[1]?.category).toBe('鱼塘水')
    expect(rows[2]?.category).toBe('阴性对照')
    expect(rows[3]?.category).toBe('鱼塘水')
    undoCopyAbove(undo, 'category')
    expect(rows[1]?.category).toBe('待分类')
    expect(rows[3]?.category).toBe('待分类')
  })

  it('renders pathogen library panel with 3 tabs and grouping sync bar', async () => {
    const snap = makeSnapshot()
    const gWrap = mount(StepGroupingAndReview, {
      props: {
        snapshot: snap,
        tags: ['待判断', '重点关注', '致病相关', '条件致病', '环境/常驻菌', '暂不关注', '测序失败', '未匹配'],
        busy: false,
      },
    })
    expect(gWrap.find('[data-testid="pathogen-sync-bar"]').exists()).toBe(true)
    gWrap.unmount()

    const kbWrap = mount(PathogenLibraryPanel, {
      props: {
        literature: {
          version: 'QCHI-PATHOGEN-2.4',
          updated: '2026-12-29',
          entry_count: 138,
          context_count: 200,
          categories: ['淡水水产', '特种养殖'],
          study_types: ['病例与流行病学'],
          sources: [
            {
              id: 'SRC-1',
              title: 'Aeromonas veronii in freshwater fish',
              url: 'https://example.org/src1',
              year: '2024',
              study_group: '病例与流行病学',
              categories: ['淡水水产'],
              hosts: ['鳜鱼'],
              taxa: ['Aeromonas veronii'],
            },
          ],
        },
        animalKb: {
          records: [],
          memories: [],
          categories: ['淡水水产', '特种养殖'],
          hosts: ['鳜鱼', '牛蛙'],
          tags: ['待判断', '重点关注'],
        },
        busy: false,
        hasProject: true,
      },
    })
    expect(kbWrap.find('[data-testid="kb-tab-literature"]').exists()).toBe(true)
    expect(kbWrap.text()).toContain('Aeromonas veronii in freshwater fish')
    await kbWrap.find('[data-testid="kb-tab-local"]').trigger('click')
    expect(kbWrap.text()).toContain('新增病原宿主关联')
    await kbWrap.find('[data-testid="kb-tab-memory"]').trigger('click')
    expect(kbWrap.text()).toContain('整理已保存项目的人工标注')
    kbWrap.unmount()
  })

  it('auto-detects host category in real time, removes jargon button text, and shows 6x6cm two-column photo crop UI', async () => {
    const snap = makeSnapshot()
    if (snap.project) {
      snap.project.meta.species = ''
      snap.project.meta.animal_category = ''
      snap.project.photos = [
        {
          id: 'b'.repeat(32),
          filename: 'plate.jpg',
          mime: 'image/jpeg',
          size_bytes: 12345,
          width: 400,
          height: 200,
          sha256: 'c'.repeat(64),
          record_ids: ['S1-1'],
          kind: 'plate',
          caption: '菌落图',
          included: true,
          crop: { x: 0.25, y: 0, w: 0.5, h: 1 },
          width_cm: 6.0,
          height_cm: 6.0,
        },
      ]
    }
    if (snap.stats) {
      snap.stats.pathogen.category = {
        value: '',
        label: '待选择',
        source: '待选择',
        host: '',
        host_group: '',
        conflict: false,
        message: '请填写具体检测对象并选择养殖类别',
      }
    }

    const importWrap = mount(StepImportAndMeta, {
      props: {
        snapshot: snap,
        categories: ['淡水水产', '海水水产', '家禽', '家畜', '特种养殖'],
        hosts: [
          { name: '牛', group: '牛', categories: ['家畜'], aliases: ['牛', '奶牛'] },
          { name: '牛蛙', group: '蛙', categories: ['特种养殖', '淡水水产'], aliases: ['牛蛙', 'bullfrog'] },
        ],
        busy: false,
        pendingFile: null,
        sheetChoices: [],
      },
    })
    const saveBtns = importWrap.findAll('[data-testid="save-meta-btn"]')
    expect(saveBtns.length).toBe(1)
    expect(saveBtns[0]?.text()).toBe('保存')
    expect(importWrap.text()).not.toContain('保存元信息')
    await importWrap.find('#dr-meta-species').setValue('牛蛙')
    expect(importWrap.find('[data-testid="meta-category-select"]').text()).toContain('特种养殖')
    expect(importWrap.find('[data-testid="live-category-banner"]').text()).toContain('牛蛙')
    expect(importWrap.find('[data-testid="live-category-banner"]').text()).toContain('特种养殖')
    importWrap.unmount()

    if (snap.stats) {
      snap.stats.pathogen.rows = {
        'S1-1': {
          association: '条件致病报道',
          kind: 'opportunist',
          suggested_tag: '条件致病',
          priority: '优先复核',
          host_context: '资料涉及所填宿主',
          hosts: ['鳜鱼'],
          summary: '测试摘要信息',
          impact: '可能引起出血',
          level: '病例与流行病学',
          sources: [{ id: 'REF-1', title: 'Aeromonas study', url: 'https://example.org/ref' }],
          limits: '需结合临床',
          match_level: 'host',
        },
      }
    }
    const grpWrap = mount(StepGroupingAndReview, {
      props: {
        snapshot: snap,
        tags: ['待判断', '重点关注', '致病相关', '条件致病', '环境/常驻菌', '暂不关注', '测序失败', '未匹配'],
        busy: false,
      },
    })
    const autoBtn = grpWrap.find('[data-testid="auto-fill-pathogen-btn"]')
    expect(autoBtn.exists()).toBe(true)
    expect(autoBtn.text()).toBe('按病原库自动填充')
    expect(grpWrap.text()).not.toContain('未人工项')
    expect(grpWrap.text()).not.toContain('按首行填充')
    await grpWrap.find('[data-testid="open-advice-btn"]').trigger('click')
    const adviceDialog = grpWrap.find('[data-testid="advice-detail-dialog"]')
    expect(adviceDialog.exists()).toBe(true)
    expect(adviceDialog.text()).toContain('条件致病报道')
    expect(adviceDialog.text()).toContain('测试摘要信息')
    expect(adviceDialog.find('[data-testid="adopt-single-advice-btn"]').exists()).toBe(true)
    grpWrap.unmount()

    const photoWrap = mount(StepPhotoManager, {
      props: {
        snapshot: snap,
        photoKinds: { receipt: '收样照片', plate: '分离平板照片', other: '其他附图' },
        busy: false,
      },
    })
    expect(photoWrap.find('[data-testid="photo-size-badge"]').text()).toContain('6.0 × 6.0 cm')
    expect(photoWrap.find('[data-testid="photo-size-badge"]').text()).toContain('双栏')
    expect(photoWrap.find('[data-testid="open-photo-crop-btn"]').exists()).toBe(true)
    await photoWrap.find('[data-testid="open-photo-crop-btn"]').trigger('click')
    expect(photoWrap.find('[data-testid="crop-preset-1-1"]').exists()).toBe(true)
    expect(photoWrap.find('[data-testid="crop-layout-badge"]').text()).toContain('6.0 × 6.0 cm')
    expect(photoWrap.find('[data-testid="crop-save-btn"]').exists()).toBe(true)
    photoWrap.unmount()
  })

  it('supports multi-select quick group confirmation, Shift range selection, and original_code column', async () => {
    const snap = makeSnapshot()
    if (snap.project) {
      snap.project.groups = {
        G1: { id: 'G1', name: '', category: '鱼体表水', pond: 'A1', phase: '处理前', label: '', scope: 'include', confirmed: false, reason: '' },
        G2: { id: 'G2', name: '', category: '鱼体表水', pond: 'A1', phase: '处理前', label: '', scope: 'include', confirmed: false, reason: '' },
        G3: { id: 'G3', name: '', category: '鱼体表水', pond: 'A1', phase: '处理前', label: '', scope: 'include', confirmed: false, reason: '' },
        G4: { id: 'G4', name: '', category: '质控对照', pond: '', phase: '不适用', label: '', scope: 'control', confirmed: false, reason: '' },
      }
      snap.project.rows = [
        {
          id: '-1',
          original_code: 'YB-01',
          group: 'G1',
          species: '维氏气单胞菌',
          latin: 'Aeromonas veronii',
          distribution: '维氏气单胞菌(100%)',
          identity: 99.8,
          evalue: '0',
          accession: 'NR_1',
          title: '',
          query: '-1',
          tag: '待判断',
          note: '',
          reviewed: false,
          included: true,
          exclude_reason: '',
          flags: [],
        },
        {
          id: '-2',
          original_code: '',
          group: 'G2',
          species: '测序失败 浓度低',
          latin: '测序失败',
          distribution: '-',
          identity: null,
          evalue: '',
          accession: '',
          title: '',
          query: '-2',
          tag: '测序失败',
          note: '模板浓度偏低，未获得有效测序信号',
          reviewed: false,
          included: true,
          exclude_reason: '',
          flags: ['测序失败', '未匹配'],
        },
      ]
    }
    const wrapper = mount(StepGroupingAndReview, {
      props: {
        snapshot: snap,
        tags: ['待判断', '重点关注', '致病相关', '条件致病', '环境/常驻菌', '暂不关注', '测序失败', '未匹配'],
        busy: false,
      },
    })

    // 原始编号与序列号均可见，测序失败行默认纳入报告
    const ocodeInput0 = wrapper.find('[data-testid="row-original-code-0"]')
    expect((ocodeInput0.element as HTMLInputElement).value).toBe('YB-01')
    expect(wrapper.text()).toContain('-1')
    expect(wrapper.text()).not.toContain('不入对外报告')

    // 范围确认 1-2
    await wrapper.find('[data-testid="group-confirm-start"]').setValue(1)
    await wrapper.find('[data-testid="group-confirm-end"]').setValue(2)
    await wrapper.find('[data-testid="group-confirm-range-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="group-confirmed-count"]').text()).toContain('2 / 4')

    // 反选 -> 2 / 4 (G3, G4)
    await wrapper.find('[data-testid="group-confirm-invert-btn"]').trigger('click')
    expect(snap.project?.groups.G1?.confirmed).toBe(false)
    expect(snap.project?.groups.G3?.confirmed).toBe(true)

    // 全选 / 清空
    await wrapper.find('[data-testid="group-confirm-all-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="group-confirmed-count"]').text()).toContain('4 / 4')
    await wrapper.find('[data-testid="group-confirm-clear-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="group-confirmed-count"]').text()).toContain('0 / 4')

    // Shift 连续勾选 0 -> 2（click 事件派发时浏览器/jsdom 已自动翻转 checked）
    const cb0 = wrapper.find('[data-testid="group-confirm-cb-0"]')
    const cb2 = wrapper.find('[data-testid="group-confirm-cb-2"]')
    await cb0.trigger('click')
    await cb2.trigger('click', { shiftKey: true })
    expect(wrapper.find('[data-testid="group-confirmed-count"]').text()).toContain('3 / 4')
    wrapper.unmount()
  })

  it('supports photo rotation, per-card sample assignment after batch upload, and LLM status display', async () => {
    const snap = makeSnapshot()
    if (snap.project) {
      snap.project.groups = {
        S1: { id: 'S1', name: '鱼水样', category: '鱼体表水', pond: 'A1', phase: '处理前', label: '', scope: 'include', confirmed: true, reason: '' },
        S2: { id: 'S2', name: '鳃丝样', category: '鱼鳃', pond: 'A1', phase: '处理前', label: '', scope: 'include', confirmed: true, reason: '' },
      }
      snap.project.rows = [
        {
          id: 'r1', group: 'S1', species: '维氏气单胞菌', latin: 'Aeromonas veronii',
          distribution: '维氏气单胞菌(100%)', identity: 99.5, evalue: '0', accession: 'NR_1',
          title: '', query: '-1', tag: '重点关注', note: '', reviewed: true, included: true, exclude_reason: '', flags: [],
        },
        {
          id: 'r2', group: 'S2', species: '大肠杆菌', latin: 'Escherichia coli',
          distribution: '大肠杆菌(100%)', identity: 99.1, evalue: '0', accession: 'NR_2',
          title: '', query: '-2', tag: '待判断', note: '', reviewed: true, included: true, exclude_reason: '', flags: [],
        },
      ]
      snap.project.photos = [
        {
          id: 'd'.repeat(32),
          filename: 'batch1.jpg',
          mime: 'image/jpeg',
          size_bytes: 10000,
          width: 400,
          height: 300,
          sha256: '1'.repeat(64),
          record_ids: ['r1'],
          kind: 'plate',
          caption: '平板1',
          included: true,
          crop: { x: 0.125, y: 0, w: 0.75, h: 1 },
          width_cm: 6.0,
          height_cm: 6.0,
        },
        {
          id: 'e'.repeat(32),
          filename: 'batch2.jpg',
          mime: 'image/jpeg',
          size_bytes: 12000,
          width: 300,
          height: 400,
          sha256: '2'.repeat(64),
          record_ids: [],
          kind: 'plate',
          caption: '平板2',
          included: true,
          crop: { x: 0, y: 0.125, w: 1, h: 0.75 },
          width_cm: 6.0,
          height_cm: 6.0,
        },
      ]
    }

    const photoWrap = mount(StepPhotoManager, {
      props: {
        snapshot: snap,
        photoKinds: { receipt: '收样照片', plate: '分离平板照片', other: '其他附图' },
        busy: false,
      },
    })

    // 卡片级旋转按钮
    await photoWrap.findAll('[data-testid="rotate-photo-left-btn"]')[0]!.trigger('click')
    await photoWrap.findAll('[data-testid="rotate-photo-right-btn"]')[0]!.trigger('click')
    const rotateEvents = photoWrap.emitted('rotate')
    expect(rotateEvents?.[0]).toEqual(['d'.repeat(32), -90])
    expect(rotateEvents?.[1]).toEqual(['d'.repeat(32), 90])

    // 批量导入后卡片下直接选择所属样本
    const selectors = photoWrap.findAll('[data-testid="photo-sample-selector"]')
    expect(selectors.length).toBe(2)
    await selectors[1]!.find('[data-testid="photo-sample-pill-S2"]').trigger('click')
    const updateEvents = photoWrap.emitted('update')
    expect(updateEvents?.[0]?.[0]).toEqual({ photo_id: 'e'.repeat(32), sample_ids: ['S2'] })

    // 第二张图支持一键「同上」沿用上一张图的关联样本
    await selectors[1]!.find('[data-testid="photo-sample-copy-above-btn"]').trigger('click')
    expect(updateEvents?.[1]?.[0]).toEqual({ photo_id: 'e'.repeat(32), sample_ids: ['S1'] })

    // 打开裁切弹窗后包含旋转按钮
    await photoWrap.findAll('[data-testid="open-photo-crop-btn"]')[0]!.trigger('click')
    expect(photoWrap.find('[data-testid="crop-rotate-left-btn"]').exists()).toBe(true)
    expect(photoWrap.find('[data-testid="crop-rotate-right-btn"]').exists()).toBe(true)
    await photoWrap.find('[data-testid="crop-rotate-right-btn"]').trigger('click')
    expect(photoWrap.emitted('rotate')?.[2]).toEqual(['d'.repeat(32), 90])
    photoWrap.unmount()

    // AI 面板展示系统 LLM 状态（未配置 vs 已就绪）
    const unconfWrap = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'llm_api',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
        llmStatus: {
          configured: false,
          model: 'deepseek-v4-flash',
          base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
          key_source: '',
          model_source: 'advanced_settings.ai_model',
        },
      },
    })
    expect(unconfWrap.find('[data-testid="llm-status-hint"]').text()).toContain('尚未检测到')
    unconfWrap.unmount()

    const okWrap = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'llm_api',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
        llmStatus: {
          configured: true,
          model: 'qwen-plus',
          base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
          key_source: 'api_keys.dashscope',
          model_source: 'advanced_settings.ai_model',
        },
      },
    })
    expect(okWrap.find('[data-testid="llm-status-hint"]').text()).toContain('qwen-plus')
    expect(okWrap.find('[data-testid="llm-status-hint"]').text()).toContain('已就绪')
    okWrap.unmount()
  })

  it('shows electron login button and uses web_qianwen defaults in collaborative review', async () => {
    const snap = makeSnapshot()
    const wrapper = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [
          { id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' },
          { id: 'qianwen', name: '通义千问', url: 'https://www.qianwen.com/' },
        ],
        aiChannel: 'electron_window',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
      },
    })

    const loginBtn = wrapper.find('[data-testid="electron-open-login-btn"]')
    expect(loginBtn.exists()).toBe(true)
    await loginBtn.trigger('click')
    expect(wrapper.emitted('electron-open-login')?.[0]).toEqual(['deepseek'])

    const draftSelect = wrapper.find('#dr-collab-draft')
    const reviewSelect = wrapper.find('#dr-collab-review')
    const draftHtml = draftSelect.html()
    expect(draftHtml).toContain('web_qianwen')
    expect(draftHtml).not.toContain('web_qwen')
    expect((draftSelect.element as HTMLSelectElement).value).toBe('web_deepseek')
    expect((reviewSelect.element as HTMLSelectElement).value).toBe('web_qianwen')

    await wrapper.find('[data-testid="start-collab-btn"]').trigger('click')
    expect(wrapper.emitted('start-collab')?.[0]).toEqual(['web_deepseek', 'web_qianwen'])
    wrapper.unmount()
  })

  it('shows cancel button and stopped worker warning for running collaborative review', async () => {
    const snap = makeSnapshot()
    const wrapper = mount(StepAiKnowledgeReview, {
      props: {
        snapshot: snap,
        providers: [{ id: 'deepseek', name: 'DeepSeek', url: 'https://chat.deepseek.com/' }],
        aiChannel: 'electron_window',
        busy: false,
        inboxItems: [],
        pairingCode: '',
        probeState: null,
        promptText: '',
        animalKb: { records: [], memories: [], categories: ['淡水水产'], hosts: ['鳜鱼'], tags: ['重点关注'] },
        workerStates: [
          {
            provider: 'web_deepseek',
            label: 'DeepSeek',
            url: 'https://chat.deepseek.com/',
            running: false,
            windowOpen: false,
            activeTaskId: '',
            needsAttention: false,
            message: '已停止',
            updatedAt: '',
          },
        ],
        collabRun: {
          run_id: '7b1cb96d-1234-5678',
          status: 'running',
          run: {
            id: '7b1cb96d-1234-5678',
            status: 'running',
            objective: '16S 协同审校',
            steps: [
              { id: 'draft', agent_id: 'dr_drafter', status: 'running', provider: 'web_deepseek' },
              { id: 'review', agent_id: 'dr_reviewer', status: 'pending', provider: 'web_qianwen' },
            ],
            recovery: null,
          },
          parsed: null,
        },
        collabBusy: true,
      },
    })

    expect(wrapper.find('[data-testid="collab-worker-stopped-warn"]').exists()).toBe(true)
    const cancelBtn = wrapper.find('[data-testid="cancel-collab-btn"]')
    expect(cancelBtn.exists()).toBe(true)
    await cancelBtn.trigger('click')
    expect(wrapper.emitted('cancel-collab')).toBeTruthy()
    wrapper.unmount()
  })

  it('supports no-growth sample groups in StepPhotoManager and StepGroupingAndReview', async () => {
    const snap = makeSnapshot()
    if (snap.project) {
      snap.project.groups['2202'] = {
        id: '2202',
        name: '',
        category: '肝脏拭子',
        pond: '',
        phase: '待确认',
        label: '',
        scope: 'include',
        confirmed: true,
        reason: '',
        culture_result: 'no_growth',
        manual_group: true,
        note: '平板分离培养未见菌落生长，未进行 16S 测序',
        total: 0,
        count: 0,
      }
      snap.project.photos = [
        {
          id: 'f'.repeat(32),
          filename: '_cgi-bin_mmwebwx-bin_webwxgetmsgimg__MsgID=5938816571453752215_webfilehelper.jfif',
          mime: 'image/jpeg',
          size_bytes: 12000,
          width: 900,
          height: 2000,
          sha256: 'a'.repeat(64),
          record_ids: [],
          group_ids: ['2202'],
          kind: 'plate',
          caption: '无菌落平板',
          included: true,
        },
      ]
    }

    const photoWrap = mount(StepPhotoManager, {
      props: {
        snapshot: snap,
        photoKinds: { receipt: '收样照片', plate: '分离平板照片', other: '其他附图' },
        busy: false,
      },
    })

    // 1. 通过 photo.group_ids 高亮无 16S 记录的样本组 2202
    const pill2202 = photoWrap.find('[data-testid="photo-sample-pill-2202"]')
    expect(pill2202.exists()).toBe(true)
    expect(pill2202.classes()).toContain('active')
    expect(photoWrap.find('[data-testid="photo-sample-pill-all"]').classes()).not.toContain('active')

    // 2. 长文件名应用单行省略样式并保留 title 提示；支持 .jfif 选择
    const nameEl = photoWrap.find('.dr-photo-filename')
    expect(nameEl.exists()).toBe(true)
    expect(nameEl.attributes('title')).toContain('webfilehelper.jfif')
    const fileInput = photoWrap.find('input[type="file"]')
    expect(fileInput.attributes('accept')).toContain('.jfif')

    // 3. 快捷补录无菌落样本支持批量分隔输入
    await photoWrap.find('[data-testid="photo-add-no-growth-input"]').setValue('2203、2205')
    await photoWrap.find('[data-testid="photo-add-no-growth-btn"]').trigger('click')
    expect(photoWrap.emitted('add-no-growth-groups')?.[0]).toEqual([['2203', '2205'], ''])
    photoWrap.unmount()

    // 4. StepGroupingAndReview 支持展示无菌落徽章、批量补录与删除手工无菌落组
    const groupWrap = mount(StepGroupingAndReview, {
      props: {
        snapshot: snap,
        tags: ['致病相关', '条件致病', '待判断'],
        busy: false,
      },
    })
    expect(groupWrap.text()).toContain('无菌落')
    await groupWrap.find('[data-testid="group-add-no-growth-input"]').setValue('2206, 2207')
    await groupWrap.find('[data-testid="group-add-no-growth-btn"]').trigger('click')
    expect(groupWrap.emitted('add-no-growth-groups')?.[0]).toEqual([['2206', '2207'], ''])

    const removeBtn = groupWrap.find('[data-testid="remove-manual-group-2202"]')
    expect(removeBtn.exists()).toBe(true)
    await removeBtn.trigger('click')
    expect(groupWrap.emitted('remove-manual-group')?.[0]).toEqual(['2202'])
    groupWrap.unmount()
  })

  it('supports editing logistics, sample condition (received), and report date in StepImportAndMeta', async () => {
    const snap = makeSnapshot()
    const wrapper = mount(StepImportAndMeta, {
      props: {
        snapshot: snap,
        categories: ['淡水水产', '海水水产', '特种养殖'],
        hosts: [{ name: '鳜鱼', group: '鱼类', categories: ['淡水水产'], aliases: ['鳜鱼'] }],
        busy: false,
        pendingFile: null,
        sheetChoices: [],
      },
    })

    const logisticsInput = wrapper.find('#dr-meta-logistics')
    const receivedInput = wrapper.find('#dr-meta-received')
    const reportDateInput = wrapper.find('#dr-meta-report-date')
    expect(logisticsInput.exists()).toBe(true)
    expect(receivedInput.exists()).toBe(true)
    expect(reportDateInput.exists()).toBe(true)

    await logisticsInput.setValue('顺丰冷链 SF998877')
    await receivedInput.setValue('冰袋完好，包装无渗漏')
    await reportDateInput.setValue('2026-12-30')
    await wrapper.find('[data-testid="save-meta-btn"]').trigger('click')

    const emitted = wrapper.emitted('save-meta')
    expect(emitted).toBeTruthy()
    expect(emitted?.[0]?.[0]).toMatchObject({
      logistics: '顺丰冷链 SF998877',
      received: '冰袋完好，包装无渗漏',
      report_date: '2026-12-30',
    })
    wrapper.unmount()
  })
})
