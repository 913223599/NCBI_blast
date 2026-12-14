import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import GenusRulesPanel from '../modules/taxonomy/components/GenusRulesPanel.vue'
import type { GenusRuleItem } from '../../../bridge/domains/biobankPreservation'

const sampleRules: GenusRuleItem[] = [
  {
    genus_code: 'ADBE',
    genus_cn: '爱德华氏菌',
    genus_latin: 'Edwardsiella',
    sheet_name: 'ADBE',
    is_builtin: true,
    category: 'B',
    is_phage: false,
    notes: '',
    in_stock_count: 6,
    box_count: 1,
    max_serial: 6,
    gap_serials: [],
    gap_count: 0,
    next_serial: 7,
    next_sample_code: 'ADBE0007',
    next_position: 'ADBE-AA-19~21',
  },
  {
    genus_code: 'ADPE',
    genus_cn: '爱德华氏菌',
    genus_latin: 'Edwardsiella',
    sheet_name: 'ADPE',
    is_builtin: true,
    category: 'P',
    is_phage: true,
    notes: '',
    in_stock_count: 0,
    box_count: 0,
    max_serial: 0,
    gap_serials: [],
    gap_count: 0,
    next_serial: 1,
    next_sample_code: 'ADPE0001',
    next_position: 'ADPE-AA-01~03',
  },
  {
    genus_code: 'ZJ',
    genus_cn: '杂菌',
    genus_latin: '',
    sheet_name: '杂菌',
    is_builtin: true,
    notes: '',
    in_stock_count: 2,
    box_count: 1,
    max_serial: 2,
    gap_serials: [],
    gap_count: 0,
    next_serial: 3,
    next_sample_code: 'ZJ0003',
    next_position: 'ZJ-AA-07~09',
  },
  {
    genus_code: 'SMPS',
    genus_cn: '沙门氏菌',
    genus_latin: 'Salmonella',
    sheet_name: 'SMPS',
    is_builtin: true,
    notes: '',
    in_stock_count: 12,
    box_count: 1,
    max_serial: 12,
    gap_serials: [],
    gap_count: 0,
    next_serial: 13,
    next_sample_code: 'SMPS0013',
    next_position: 'SMPS-AA-37~39',
  },
]

const listGenusRulesMock = vi.fn(async () => ({ rules: sampleRules }))
const suggestGenusCodeMock = vi.fn(async (payload: { category?: 'B' | 'P' }) => ({
  suggested_code: payload.category === 'P' ? 'MGPM' : 'MGBM',
  genus_cn: '摩根菌属',
  genus_latin: 'Morganella',
  conflict: false,
  formula_note: '公式推导',
}))
const upsertGenusRuleMock = vi.fn(async () => ({
  rule: {
    ...sampleRules[1]!,
    genus_code: 'MGPM',
    genus_cn: '摩根菌属',
    genus_latin: 'Morganella',
    sheet_name: 'MGPM',
  },
}))
const syncGenusRulesFromRemoteMock = vi.fn(async () => ({ ok: true, added_count: 0, rules: sampleRules }))

const mockBridge = {
  listGenusRules: listGenusRulesMock,
  suggestGenusCode: suggestGenusCodeMock,
  upsertGenusRule: upsertGenusRuleMock,
  syncGenusRulesFromRemote: syncGenusRulesFromRemoteMock,
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: vi.fn(() => () => {}),
}))

describe('GenusRulesPanel 细菌与噬菌体属码分离展示', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    listGenusRulesMock.mockClear()
    suggestGenusCodeMock.mockClear()
    upsertGenusRuleMock.mockClear()
  })

  it('默认仅展示细菌属码，切换标签后仅展示噬菌体属码，互不混排且兼容兜底识别', async () => {
    const wrapper = mount(GenusRulesPanel)
    await flushPromises()

    const bacteriaTab = wrapper.find('[data-testid="genus-tab-bacteria"]')
    const phageTab = wrapper.find('[data-testid="genus-tab-phage"]')
    expect(bacteriaTab.exists()).toBe(true)
    expect(phageTab.exists()).toBe(true)
    expect(bacteriaTab.text()).toContain('2')
    expect(phageTab.text()).toContain('2')

    const bacteriaCodes = wrapper.findAll('tbody tr td.mono-bold').map((td) => td.text().trim())
    expect(bacteriaCodes).toEqual(['ADBE', 'ZJ'])

    await phageTab.trigger('click')
    const phageCodes = wrapper.findAll('tbody tr td.mono-bold').map((td) => td.text().trim())
    expect(phageCodes).toEqual(['ADPE', 'SMPS'])
  })

  it('公式推算联动当前分类传递 category=B 或 P，保存噬菌体属码自动切至噬菌体视图', async () => {
    const wrapper = mount(GenusRulesPanel)
    await flushPromises()

    const inputs = wrapper.findAll('.add-rule-row input.wb-input')
    await inputs[0]!.setValue('摩根菌属')
    await inputs[1]!.setValue('Morganella')

    await wrapper.find('[data-testid="suggest-genus-btn"]').trigger('click')
    await flushPromises()
    expect(suggestGenusCodeMock).toHaveBeenLastCalledWith({
      genus_cn: '摩根菌属',
      genus_latin: 'Morganella',
      category: 'B',
    })

    await wrapper.find('[data-testid="genus-tab-phage"]').trigger('click')
    await wrapper.find('[data-testid="suggest-genus-btn"]').trigger('click')
    await flushPromises()
    expect(suggestGenusCodeMock).toHaveBeenLastCalledWith({
      genus_cn: '摩根菌属',
      genus_latin: 'Morganella',
      category: 'P',
    })
    expect((wrapper.find('[data-testid="rule-code-input"]').element as HTMLInputElement).value).toBe('MGPM')

    // 切回细菌标签后保存 MGPM，应自动跳至噬菌体标签
    await wrapper.find('[data-testid="genus-tab-bacteria"]').trigger('click')
    await wrapper.find('[data-testid="save-genus-rule-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="genus-tab-phage"]').classes()).toContain('active')
  })
})
