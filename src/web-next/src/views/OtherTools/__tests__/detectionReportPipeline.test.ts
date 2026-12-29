import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import OtherToolsView from '../../OtherToolsView.vue'
import StepPreviewAndExport from '../modules/detection_report/components/StepPreviewAndExport.vue'
import StepAiKnowledgeReview from '../modules/detection_report/components/StepAiKnowledgeReview.vue'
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
        interpretation: '检出意义：检出维氏气单胞菌。\n\n菌群背景：\n\n样本关联：',
        limitations: '鉴定分辨率：16S rRNA 提供候选线索。\n\n定量与比较边界：\n\n质控与资料完整性：',
        recommendations: '优先复核：建议复核S1样本。\n\n补充证据：\n\n结果使用：',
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

  it('shows release gate errors and disables final export until all checks pass', () => {
    const snap = makeSnapshot({ release_errors: ['请填写审核人', '请核对参考资料'] })
    const wrapper = mount(StepPreviewAndExport, {
      props: {
        snapshot: snap,
        busy: false,
        previewUrl: '/api/other_tools/detection_report/preview/html?project_id=abc',
      },
    })
    expect(wrapper.findAll('.gate-error-item').length).toBe(2)
    const finalDocxBtn = wrapper.find('[data-testid="export-final-docx-btn"]')
    expect((finalDocxBtn.element as HTMLButtonElement).disabled).toBe(true)
    wrapper.unmount()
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
})
