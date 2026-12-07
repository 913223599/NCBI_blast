import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const mockBridge = vi.hoisted(() => ({
  db_load_all: vi.fn((cb?: (res: Record<string, unknown>) => void) => {
    cb?.({ freezers: [], records: [], total_count: 0 })
    return Promise.resolve()
  }),
  listLysisLinks: vi.fn(),
  getLysisLinkSummary: vi.fn(),
  saveLysisLinks: vi.fn(),
  deleteLysisLink: vi.fn(),
}))

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: () => () => {},
}))

vi.mock('../../../composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({
    confirm: vi.fn().mockResolvedValue(true),
  }),
}))

import LysisLinkDialog from '../LysisLinkDialog.vue'
import StrainListTable from '../list/StrainListTable.vue'
import { useStrainStore, type StrainRecord } from '../../../stores/strain'
import { SPOT_GRADE_SCORE_MAP, scoreToSpotGrade, spotGradeToScore } from '../../../utils/lysisGrading'

// 登记弹窗通过 <Teleport to="body"> 挂载，因此查询与交互需直接面向 document.body
let activeDialog: ReturnType<typeof mount> | null = null

function mountDialog(): ReturnType<typeof mount> {
  activeDialog = mount(LysisLinkDialog)
  return activeDialog
}

function bodyEl<T extends Element = HTMLElement>(selector: string): T {
  const el = document.body.querySelector<T>(selector)
  if (!el) throw new Error(`未找到元素: ${selector}`)
  return el
}

function bodyExists(selector: string): boolean {
  return document.body.querySelector(selector) !== null
}

async function bodyClick(selector: string): Promise<void> {
  bodyEl<HTMLElement>(selector).click()
  await flushPromises()
}

async function bodySetValue(selector: string, value: string): Promise<void> {
  const el = bodyEl<HTMLInputElement | HTMLSelectElement>(selector)
  el.value = value
  el.dispatchEvent(new Event('input', { bubbles: true }))
  el.dispatchEvent(new Event('change', { bubbles: true }))
  await flushPromises()
}

/** 画布内候选卡片单击（pointerdown 命中卡片 + window pointerup，未达拖拽阈值） */
async function pointerClickCard(recordId: string, x = 10, y = 10): Promise<void> {
  const card = bodyEl<HTMLElement>(`.candidate-card[data-record-id="${recordId}"]`)
  card.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX: x, clientY: y, button: 0 }))
  window.dispatchEvent(new MouseEvent('pointerup', { clientX: x, clientY: y }))
  await flushPromises()
}

afterEach(() => {
  activeDialog?.unmount()
  activeDialog = null
  document.body.innerHTML = ''
})

function makeRecord(partial: Partial<StrainRecord> & { id: string }): StrainRecord {
  return {
    name: partial.id,
    accession: '',
    species: '',
    strain: '',
    sampleType: 'Bacteria',
    sequenceType: 'DNA',
    source: '',
    host: '',
    country: '',
    collectionDate: '',
    sampleCode: '',
    metadata: {},
    addedAt: '',
    ...partial,
  } as StrainRecord
}

const PHAGE = makeRecord({
  id: 'phage-1',
  name: 'T4 Phage',
  sampleCode: 'PHG-T4',
  sampleType: 'Phage',
  species: 'Escherichia phage T4',
})
const HOST_K12 = makeRecord({
  id: 'host-1',
  name: 'E. coli K12',
  sampleCode: 'BAC-K12',
  sampleType: 'Bacteria',
  species: 'Escherichia coli',
  strain: 'K12',
})
const HOST_B = makeRecord({
  id: 'host-2',
  name: 'E. coli B',
  sampleCode: 'BAC-B',
  sampleType: 'Bacteria',
  species: 'Escherichia coli',
  strain: 'B',
})
const HOST_C = makeRecord({
  id: 'host-3',
  name: 'E. coli C',
  sampleCode: 'BAC-C',
  sampleType: 'Bacteria',
  species: 'Escherichia coli',
  strain: 'C',
})

function domRect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    x: left,
    y: top,
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  } as DOMRect
}

function existingPhageLink() {
  return {
    assay_id: 'assay-1',
    direction: 'as_phage',
    partner_id: 'host-1',
    partner_name: 'E. coli K12',
    partner_sample_code: 'BAC-K12',
    partner_species: 'Escherichia coli',
    partner_type: 'bacteria',
    phage_sample_id: 'phage-1',
    host_strain_id: 'host-1',
    lysis_score: 3,
    eop: 0.85,
    notes: 'clear plaques',
    assay_count: 1,
  }
}

describe('噬菌体 ⇄ 菌株裂解关联联动弹窗', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()

    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12, HOST_B]

    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [existingPhageLink()],
      as_host: [],
      count: 1,
    })
    mockBridge.getLysisLinkSummary.mockResolvedValue({
      success: true,
      as_phage: { 'phage-1': 1 },
      as_host: { 'host-1': 1 },
      total_links: 1,
    })
    mockBridge.saveLysisLinks.mockImplementation(async () => ({
      success: true,
      created_count: 1,
      updated_count: 0,
      skipped_count: 0,
      items: [{ id: 'assay-2' }],
    }))
    mockBridge.deleteLysisLink.mockResolvedValue({ success: true, id: 'assay-1' })
  })

  it('从噬菌体发起：自动带入对象、回显已关联并隐藏重复候选、多选登记与编辑解除', async () => {
    const strain = useStrainStore()
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    // 弹窗挂载到 body 顶层，不被详情弹窗遮挡
    expect(bodyExists('[data-testid="lysis-link-dialog"]')).toBe(true)
    expect(bodyEl('[data-testid="lysis-link-dialog"]').parentElement).toBe(document.body)
    expect(bodyEl('[data-testid="lysis-link-anchor"]').textContent).toContain('PHG-T4')
    expect(bodyEl('[data-testid="lysis-link-anchor"]').textContent).toContain('噬菌体')

    // 已关联回显（含指标）；裂解等级与配型谱同一枚举（裂解评分 3 → ++）
    const rows = [...document.body.querySelectorAll('[data-testid="lysis-link-existing-row"]')]
    expect(rows).toHaveLength(1)
    expect(rows[0]!.textContent).toContain('E. coli K12')
    expect(rows[0]!.textContent).toContain('BAC-K12')
    expect(bodyEl<HTMLSelectElement>('[data-testid="lysis-link-score-select"]').value).toBe('++')
    expect(bodyEl<HTMLInputElement>('[data-testid="lysis-link-eop-input"]').value).toBe('0.85')

    // 已移除卡片额外打勾角标，选中态仅由原生复选框 + 卡片高亮表达
    expect(document.body.querySelector('.candidate-tick')).toBeNull()

    // 已关联菌株不再出现在候选中（去重）
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-1"]')).toBe(false)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-2"]')).toBe(true)

    // 多选登记（默认等级 ++ → 评分 3 + 默认 EOP）
    await bodySetValue('[data-testid="lysis-link-default-eop"]', '0.5')
    await bodyClick('[data-testid="lysis-link-candidate-check-host-2"]')
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')

    await bodyClick('[data-testid="lysis-link-save-btn"]')

    expect(mockBridge.saveLysisLinks).toHaveBeenCalledTimes(1)
    const savePayload = mockBridge.saveLysisLinks.mock.calls[0]![0] as Record<string, unknown>
    expect(savePayload.anchor_type).toBe('phage')
    expect(savePayload.anchor_record_id).toBe('phage-1')
    expect(savePayload.targets).toEqual([
      { record_id: 'host-2', lysis_score: 3, spot_grade: '++', eop: 0.5 },
    ])

    // 编辑已有关联：复用 assay_id 更新同一配型测定行（等级 → 评分 1）
    await bodySetValue('[data-testid="lysis-link-score-select"]', '±')
    await bodyClick('[data-testid="lysis-link-update-btn"]')

    expect(mockBridge.saveLysisLinks).toHaveBeenCalledTimes(2)
    const updatePayload = mockBridge.saveLysisLinks.mock.calls[1]![0] as {
      targets: Array<Record<string, unknown>>
    }
    expect(updatePayload.targets[0]).toMatchObject({
      record_id: 'host-1',
      assay_id: 'assay-1',
      lysis_score: 1,
      spot_grade: '±',
      notes: 'clear plaques',
    })
    // 等级枚举与分值映射与配型谱一致
    expect(SPOT_GRADE_SCORE_MAP['±']).toBe(1)
    expect(spotGradeToScore(updatePayload.targets[0]!.spot_grade)).toBe(
      updatePayload.targets[0]!.lysis_score
    )

    // 解除已有关联
    await bodyClick('[data-testid="lysis-link-delete-btn"]')
    expect(mockBridge.deleteLysisLink).toHaveBeenCalledWith('assay-1')
    expect(mockBridge.getLysisLinkSummary).toHaveBeenCalled()
  })

  it('从菌株发起：目标池自动切换为噬菌体并回显被裂解方向', async () => {
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'host-1',
      as_phage: [],
      as_host: [
        {
          ...existingPhageLink(),
          assay_id: 'assay-9',
          direction: 'as_host',
          partner_id: 'phage-1',
          partner_name: 'T4 Phage',
          partner_sample_code: 'PHG-T4',
          partner_species: 'Escherichia phage T4',
          partner_type: 'phage',
        },
      ],
      count: 1,
    })

    const strain = useStrainStore()
    strain.openLysisLinkDialog({ recordId: 'host-1', recordName: 'BAC-K12', recordType: 'Bacteria' })

    mountDialog()
    await flushPromises()

    expect(bodyEl('[data-testid="lysis-link-anchor"]').textContent).toContain('菌株')
    expect(bodyEl('[data-testid="lysis-link-existing-row"]').textContent).toContain('T4 Phage')
    // 已关联噬菌体被隐藏，仅剩未关联候选不应出现已关联项
    expect(bodyExists('[data-testid="lysis-link-candidate-check-phage-1"]')).toBe(false)
  })

  it('候选池不做 top-N 截断：大批量多菌属菌株全部可选', async () => {
    const strain = useStrainStore()
    const genera = ['QDBA', 'HJBV', 'KLBK', 'YBBB']
    const hosts: StrainRecord[] = []
    for (let i = 0; i < 260; i += 1) {
      const genus = genera[i % genera.length]!
      hosts.push(
        makeRecord({
          id: `host-${i}`,
          name: `${genus}-${i}`,
          sampleCode: `${genus}${String(i).padStart(4, '0')}`,
          sampleType: 'Bacteria',
          species: `属${i % genera.length}`,
        }),
      )
    }
    strain.records = [PHAGE, ...hosts]
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    expect(bodyEl('[data-testid="lysis-link-candidate-count"]').textContent).toContain('260')
    // 跨越旧版 200 条截断线的尾部候选与其他菌属候选均可见
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-259"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-201"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-0"]')).toBe(true)
  })

  it('在候选网格拖拽框选可批量选中，松开后清除选框并保留结果', async () => {
    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12, HOST_B, HOST_C]
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    const grid = bodyEl('[data-testid="lysis-link-candidate-grid"]')
    grid.getBoundingClientRect = () => domRect(0, 0, 400, 300)

    const cardRects: Record<string, DOMRect> = {
      'host-1': domRect(0, 0, 100, 30),
      'host-2': domRect(110, 0, 100, 30),
      'host-3': domRect(0, 100, 100, 30),
    }
    for (const card of document.body.querySelectorAll<HTMLElement>('.candidate-card[data-record-id]')) {
      const id = card.dataset.recordId || ''
      card.getBoundingClientRect = () => cardRects[id] || domRect(0, 0, 0, 0)
    }

    grid.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX: 0, clientY: 0, button: 0 }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 120, clientY: 60 }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 130, clientY: 70 }))
    await flushPromises()

    expect(bodyExists('[data-testid="lysis-link-marquee"]')).toBe(true)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('2')

    window.dispatchEvent(new MouseEvent('pointerup', { clientX: 130, clientY: 70 }))
    await flushPromises()

    expect(bodyExists('[data-testid="lysis-link-marquee"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('2')
    expect(bodyEl('[data-testid="lysis-link-candidate-check-host-1"]').closest('.candidate-card')?.classList.contains('selected')).toBe(true)
    expect(bodyEl('[data-testid="lysis-link-candidate-check-host-3"]').closest('.candidate-card')?.classList.contains('selected')).toBe(false)
  })

  it('已关联对象显隐开关：默认隐藏，开启后以已关联状态回显且不可重复登记', async () => {
    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12, HOST_B]
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    // 默认隐藏已关联对象
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-1"]')).toBe(false)

    // 设定搜索词并勾选一个未关联候选
    await bodySetValue('[data-testid="lysis-link-search"]', 'E. coli')
    await bodyClick('[data-testid="lysis-link-candidate-check-host-2"]')
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')

    // 开启开关：已关联对象以标签形式回显，复选框禁用；搜索词与已选集合保持不变
    await bodyClick('[data-testid="lysis-link-show-linked"]')
    expect(bodyEl<HTMLInputElement>('[data-testid="lysis-link-search"]').value).toBe('E. coli')
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-1"]')).toBe(true)
    expect(bodyEl<HTMLInputElement>('[data-testid="lysis-link-candidate-check-host-1"]').disabled).toBe(true)
    const linkedBadge = bodyEl('[data-testid="lysis-link-candidate-linked-badge"]')
    expect(linkedBadge.textContent).toContain('已关联')
    expect(linkedBadge.textContent).toContain('++')

    // 画笔模式同样不能对已关联对象重复标记
    await bodyClick('[data-testid="lysis-link-mode-brush"]')
    await pointerClickCard('host-1')
    expect(bodyExists('[data-testid="lysis-link-candidate-grade-host-1"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')

    // 关闭开关后重新隐藏，已选集合不受影响
    await bodyClick('[data-testid="lysis-link-mode-select"]')
    await bodyClick('[data-testid="lysis-link-show-linked"]')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-1"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')
  })

  it('画笔模式：单击标记不同等级并存，保存时按配型谱等级/评分口径写入', async () => {
    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12, HOST_B, HOST_C]
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    await bodyClick('[data-testid="lysis-link-mode-brush"]')
    expect(bodyExists('[data-testid="lysis-link-brush-bar"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-brush-palette"]')).toBe(true)
    // 画笔模式下由等级徽标代替复选框，避免与单击标记冲突
    expect(bodyExists('[data-testid="lysis-link-candidate-check-host-1"]')).toBe(false)

    // 先点橡皮擦激活，再点击任意等级色块应自动退出橡皮擦
    await bodyClick('[data-testid="lysis-link-brush-erase"]')
    expect(bodyEl('[data-testid="lysis-link-brush-erase"]').classList.contains('active')).toBe(true)
    await bodyClick('[data-testid="lysis-link-brush-swatch-+++"]')
    expect(bodyEl('[data-testid="lysis-link-brush-erase"]').classList.contains('active')).toBe(false)
    await pointerClickCard('host-1')
    const badgeOne = bodyEl('[data-testid="lysis-link-candidate-grade-host-1"]')
    expect(badgeOne.textContent).toContain('+++')
    expect(badgeOne.getAttribute('data-grade')).toBe('+++')

    await bodyClick('[data-testid="lysis-link-brush-swatch--"]')
    await pointerClickCard('host-2')
    expect(bodyEl('[data-testid="lysis-link-candidate-grade-host-2"]').textContent).toContain('-')
    expect(bodyEl('[data-testid="lysis-link-candidate-grade-host-1"]').textContent).toContain('+++')
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('2')

    // 重复标记以最新等级覆盖
    await bodyClick('[data-testid="lysis-link-brush-swatch-±"]')
    await pointerClickCard('host-2')
    expect(bodyEl('[data-testid="lysis-link-candidate-grade-host-2"]').getAttribute('data-grade')).toBe('±')

    await bodyClick('[data-testid="lysis-link-save-btn"]')

    expect(mockBridge.saveLysisLinks).toHaveBeenCalledTimes(1)
    const payload = mockBridge.saveLysisLinks.mock.calls[0]![0] as {
      targets: Array<Record<string, unknown>>
    }
    expect(payload.targets).toEqual([
      { record_id: 'host-1', lysis_score: 4, spot_grade: '+++', eop: null },
      { record_id: 'host-2', lysis_score: 1, spot_grade: '±', eop: null },
    ])
    // 每条目标的 spot_grade 与 lysis_score 均满足配型谱同一映射
    for (const target of payload.targets) {
      expect(spotGradeToScore(target.spot_grade)).toBe(target.lysis_score)
    }
    // 保存后待登记集合清空
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('0')
  })

  it('画笔框选：拖拽批量标记、橡皮擦清除且不误触滚动/已关联对象', async () => {
    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12, HOST_B, HOST_C]
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-T4', recordType: 'Phage' })

    mountDialog()
    await flushPromises()

    await bodyClick('[data-testid="lysis-link-mode-brush"]')
    await bodyClick('[data-testid="lysis-link-brush-swatch-CL"]')

    const grid = bodyEl('[data-testid="lysis-link-candidate-grid"]')
    grid.getBoundingClientRect = () => domRect(0, 0, 400, 300)
    const cardRects: Record<string, DOMRect> = {
      'host-1': domRect(0, 0, 100, 30),
      'host-2': domRect(110, 0, 100, 30),
      'host-3': domRect(0, 100, 100, 30),
    }
    for (const card of document.body.querySelectorAll<HTMLElement>('.candidate-card[data-record-id]')) {
      const id = card.dataset.recordId || ''
      card.getBoundingClientRect = () => cardRects[id] || domRect(0, 0, 0, 0)
    }

    grid.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX: 0, clientY: 0, button: 0 }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 130, clientY: 60 }))
    await flushPromises()

    expect(bodyExists('[data-testid="lysis-link-marquee"]')).toBe(true)
    expect(bodyEl('[data-testid="lysis-link-candidate-grade-host-1"]').getAttribute('data-grade')).toBe('CL')
    expect(bodyEl('[data-testid="lysis-link-candidate-grade-host-2"]').getAttribute('data-grade')).toBe('CL')
    expect(bodyExists('[data-testid="lysis-link-candidate-grade-host-3"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('2')

    window.dispatchEvent(new MouseEvent('pointerup', { clientX: 130, clientY: 60 }))
    await flushPromises()
    expect(bodyExists('[data-testid="lysis-link-marquee"]')).toBe(false)

    // 橡皮擦单击清除单个标记
    await bodyClick('[data-testid="lysis-link-brush-erase"]')
    await pointerClickCard('host-1')
    expect(bodyExists('[data-testid="lysis-link-candidate-grade-host-1"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('1')

    // 橡皮擦框选批量清除
    grid.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, clientX: 0, clientY: 0, button: 0 }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 200, clientY: 40 }))
    window.dispatchEvent(new MouseEvent('pointerup', { clientX: 200, clientY: 40 }))
    await flushPromises()
    expect(bodyExists('[data-testid="lysis-link-candidate-grade-host-2"]')).toBe(false)
    expect(bodyEl('[data-testid="lysis-link-selected-count"]').textContent).toContain('0')
  })
})

describe('台账列表裂解关联计数', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('噬菌体行显示「裂解 N」、菌株行显示「被裂解 N」，点击打开联动登记', async () => {
    const wrapper = mount(StrainListTable, {
      props: {
        records: [
          { representative: PHAGE, duplicates: [] },
          { representative: HOST_K12, duplicates: [] },
        ],
        selectedIds: new Set<string>(),
        visibility: { lysisLink: true, sampleCode: true },
        ledgerMode: 'all',
        lysisSummary: { as_phage: { 'phage-1': 2 }, as_host: { 'host-1': 1 }, total_links: 3 },
      },
    })

    const phageCell = wrapper.find('[data-testid="lysis-link-btn-phage-1"]')
    expect(phageCell.exists()).toBe(true)
    expect(phageCell.text()).toBe('裂解 2')

    const hostCell = wrapper.find('[data-testid="lysis-link-btn-host-1"]')
    expect(hostCell.exists()).toBe(true)
    expect(hostCell.text()).toBe('被裂解 1')

    await phageCell.trigger('click')
    const emitted = wrapper.emitted('openLysisLink')
    expect(emitted).toBeTruthy()
    expect((emitted![0]![0] as StrainRecord).id).toBe('phage-1')
  })

  it('裂解计数为 0 时台账按钮渲染灰态 empty 样式；关联弹窗对 0 分测定标记无裂解', async () => {
    const tableWrapper = mount(StrainListTable, {
      props: {
        records: [{ representative: HOST_K12, duplicates: [] }],
        selectedIds: new Set<string>(),
        visibility: { lysisLink: true, sampleCode: true },
        ledgerMode: 'all',
        lysisSummary: { as_phage: {}, as_host: {}, total_links: 0 },
      },
    })
    const zeroHostCell = tableWrapper.find('[data-testid="lysis-link-btn-host-1"]')
    expect(zeroHostCell.exists()).toBe(true)
    expect(zeroHostCell.text()).toBe('被裂解 0')
    expect(zeroHostCell.classes()).toContain('empty')

    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12]
    strain.serverTotalCount = 2
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'host-1',
      as_phage: [],
      as_host: [
        {
          assay_id: 'assay-non-lytic',
          direction: 'as_host',
          partner_id: 'phage-1',
          partner_name: 'T4 Phage',
          partner_species: 'Escherichia phage T4',
          partner_sample_code: 'PHG-T4',
          partner_strain: null,
          partner_type: 'phage',
          phage_sample_id: 'phage-1',
          phage_name: 'T4 Phage',
          host_strain_id: 'host-1',
          host_name: 'E. coli K12',
          assay_type: 'spot',
          lysis_score: 0,
          spot_grade: '-',
          eop: null,
          assay_date: '2026-12-07',
          operator: null,
          notes: null,
          panel_id: null,
          source_type: 'manual_link',
          updated_at: null,
          is_lytic: false,
        },
      ],
      count: 1,
      positive_as_host_count: 0,
      non_lytic_as_host_count: 1,
    })

    strain.openLysisLinkDialog({ recordId: 'host-1', recordName: 'BAC-K12', recordType: 'Bacteria' })
    mountDialog()
    await flushPromises()

    const existingRow = bodyEl('[data-testid="lysis-link-existing-row"]')
    expect(existingRow.textContent).toContain('无裂解')
  })
})

describe('LysisLinkDialog 键盘关闭与保存锁保护', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
  })

  it('按 Escape 键可关闭弹窗；保存提交中禁止遮罩与 Escape 误关', async () => {
    let resolveSave: ((val: unknown) => void) | null = null
    mockBridge.saveLysisLinks.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSave = resolve
        }),
    )

    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12]
    strain.serverTotalCount = 2
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-01', recordType: 'Phage' })
    mountDialog()
    await flushPromises()

    // 非保存中按 Escape 正常关闭
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(strain.lysisLinkOpen).toBe(false)

    // 重新打开进入保存中态
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-01', recordType: 'Phage' })
    await flushPromises()
    await bodyClick('[data-testid="lysis-link-candidate-check-host-1"]')
    const savePromise = bodyClick('[data-testid="lysis-link-save-btn"]')
    await flushPromises()

    // 保存期间点击遮罩与 Escape 均不应关闭弹窗
    bodyEl('.lysis-dialog-overlay').click()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(strain.lysisLinkOpen).toBe(true)

    resolveSave?.({
      success: true,
      anchor_type: 'phage',
      anchor_record_id: 'phage-1',
      created_count: 1,
      updated_count: 0,
      skipped_count: 0,
      skipped: [],
      items: [],
    })
    await savePromise
  })

  it('裂解等级采用平铺画板色块（含橡皮擦），不再使用收起下拉菜单', async () => {
    const strain = useStrainStore()
    strain.records = [PHAGE, HOST_K12]
    strain.serverTotalCount = 2
    strain.openLysisLinkDialog({ recordId: 'phage-1', recordName: 'PHG-01', recordType: 'Phage' })
    mountDialog()
    await flushPromises()

    // 默认裂解等级画板色块（6 档平铺）
    expect(bodyExists('[data-testid="lysis-link-default-score"]')).toBe(false)
    const defaultPalette = bodyEl('[data-testid="lysis-link-default-palette"]')
    const defaultSwatches = Array.from(defaultPalette.querySelectorAll('button.grade-swatch'))
    expect(defaultSwatches.map((btn) => btn.getAttribute('data-grade'))).toEqual([
      'CL',
      '+++',
      '++',
      '+',
      '±',
      '-',
    ])
    expect(defaultSwatches[0]?.textContent).toContain('5分')
    expect(defaultSwatches[5]?.textContent).toContain('0分')

    // 切换到画笔模式后平铺画板色块 + 橡皮擦，无收起下拉
    await bodyClick('[data-testid="lysis-link-mode-brush"]')
    expect(bodyExists('[data-testid="lysis-link-brush-grade"]')).toBe(false)
    const brushPalette = bodyEl('[data-testid="lysis-link-brush-palette"]')
    const brushSwatches = Array.from(brushPalette.querySelectorAll('button.grade-swatch[data-grade]'))
    expect(brushSwatches).toHaveLength(6)
    expect(bodyExists('[data-testid="lysis-link-brush-erase"]')).toBe(true)

    expect(SPOT_GRADE_SCORE_MAP['CL']).toBe(5)
    expect(scoreToSpotGrade(5)).toBe('CL')
    expect(scoreToSpotGrade(4)).toBe('+++')
  })

  it('发起对象存在同种属目标时默认筛选对应种属，支持手动切换其他或全部种属', async () => {
    const strain = useStrainStore()
    const smHost = makeRecord({
      id: 'sm-host-1',
      name: 'SMBS0015',
      sampleCode: 'SMBS0015',
      sampleType: 'Bacteria',
      species: '沙门氏菌',
    })
    const hjHost = makeRecord({
      id: 'hj-host-1',
      name: 'HJBV0001',
      sampleCode: 'HJBV0001',
      sampleType: 'Bacteria',
      species: '副溶血弧菌',
    })
    const smPhage = makeRecord({
      id: 'sm-phage-1',
      name: 'SMPS0001',
      sampleCode: 'SMPS0001',
      sampleType: 'Phage',
      species: '沙门氏菌噬菌体',
    })
    const hjPhage = makeRecord({
      id: 'hj-phage-1',
      name: 'HJPV0001',
      sampleCode: 'HJPV0001',
      sampleType: 'Phage',
      species: '副溶血弧菌噬菌体',
    })
    const paPhage = makeRecord({
      id: 'pa-phage-1',
      name: 'QDPA0001',
      sampleCode: 'QDPA0001',
      sampleType: 'Phage',
      species: '铜绿假单胞菌噬菌体',
    })

    strain.records = [smHost, hjHost, smPhage, hjPhage, paPhage]
    strain.serverTotalCount = 5
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'sm-host-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })

    // 1. 从沙门氏菌株 SMBS0015 发起：默认仅展示对应沙门氏菌噬菌体 SMPS0001
    strain.openLysisLinkDialog({ recordId: 'sm-host-1', recordName: 'SMBS0015', recordType: 'Bacteria' })
    mountDialog()
    await flushPromises()

    const speciesFilter = bodyEl<HTMLSelectElement>('[data-testid="lysis-link-species-filter"]')
    expect(speciesFilter.value).toBe('沙门氏菌')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-sm-phage-1"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-hj-phage-1"]')).toBe(false)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-pa-phage-1"]')).toBe(false)

    // 2. 手动切换至其他种属（副溶血弧菌）
    await bodySetValue('[data-testid="lysis-link-species-filter"]', '副溶血弧菌')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-hj-phage-1"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-sm-phage-1"]')).toBe(false)

    // 3. 一键切换全部种属
    await bodyClick('[data-testid="lysis-link-show-all-species"]')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-sm-phage-1"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-hj-phage-1"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-pa-phage-1"]')).toBe(true)

    // 4. 反向：从噬菌体 SMPS0001 发起，默认筛选对应沙门氏菌宿主
    strain.closeLysisLinkDialog()
    await flushPromises()
    mockBridge.listLysisLinks.mockResolvedValue({
      success: true,
      record_id: 'sm-phage-1',
      as_phage: [],
      as_host: [],
      count: 0,
    })
    strain.openLysisLinkDialog({ recordId: 'sm-phage-1', recordName: 'SMPS0001', recordType: 'Phage' })
    await flushPromises()

    expect(bodyEl<HTMLSelectElement>('[data-testid="lysis-link-species-filter"]').value).toBe('沙门氏菌')
    expect(bodyExists('[data-testid="lysis-link-candidate-check-sm-host-1"]')).toBe(true)
    expect(bodyExists('[data-testid="lysis-link-candidate-check-hj-host-1"]')).toBe(false)
  })
})
