import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import BlastResultsTable from '../BlastResultsTable.vue'
import { useBlastStore } from '../../../stores/blast'

const openExternalUrlMock = vi.fn()
const mockBridge = {
  open_external_url: openExternalUrlMock,
}

vi.mock('../../../bridge', () => ({
  getBridge: () => mockBridge,
  onEvent: vi.fn(() => () => {}),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: vi.fn(),
  }),
}))

describe('BlastResultsTable 超长文件名换行与列宽保护', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    openExternalUrlMock.mockReset()
  })

  it('为超长查询序列名渲染两行截断容器并保留完整 title 提示', () => {
    const blast = useBlastStore()
    const longQueryTitle =
      '0001_31426102900845_(-1)_[-1]::31426102900845_(-1)_1_extremely_long_suffix_for_wrapping_and_clamp_verification'
    blast.setResults([
      {
        queryTitle: longQueryTitle,
        hitTitle: 'Aeromonas veronii strain ATCC 35624',
        speciesName: 'Aeromonas veronii(100%)',
        genusStrain: 'Aeromonas · strain ATCC',
        geneSource: '16S ribosomal RNA gene',
        seqType: 'DNA',
        host: '-',
        alignLen: '1420',
        identity: 99.9,
        evalue: '0.00e+00',
        accession: 'NR_118947.1',
      },
    ])

    const wrapper = mount(BlastResultsTable, {
      props: { isTranslating: false },
    })

    const queryClamp = wrapper.find('[data-testid="blast-query-title-0"]')
    expect(queryClamp.exists()).toBe(true)
    expect(queryClamp.classes()).toContain('query-title-clamp')
    expect(queryClamp.text()).toBe(longQueryTitle)
    expect(queryClamp.attributes('title')).toBe(longQueryTitle)

    const queryCell = wrapper.find('td.col-query')
    expect(queryCell.exists()).toBe(true)
    expect(wrapper.find('td.col-ncbi .link-btn').exists()).toBe(true)
    expect(wrapper.find('td.col-actions .row-actions-group').exists()).toBe(true)
  })

  it('样式表对超长查询序列声明了强制换行与两行省略，并防止操作列按钮竖排换行', () => {
    const sfcPath = resolve(__dirname, '../BlastResultsTable.vue')
    const source = readFileSync(sfcPath, 'utf-8')
    expect(source).toContain('.query-title-clamp')
    expect(source).toContain('-webkit-line-clamp: 2')
    expect(source).toContain('overflow-wrap: anywhere')
    expect(source).toContain('word-break: break-all')
    expect(source).toContain('text-overflow: ellipsis')
    expect(source).toContain('.row-actions-group')
  })
})
