import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../../bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  getBridge: () => ({
    getHostAssayMatrix: vi.fn().mockResolvedValue({
      success: true,
      matrix_csv: 'Phage,HJBV0001,HJBV0002,HJBV0003\nHJPV0001,3,0,2\nHJPV0002,0,4,1',
      row_labels: ['HJPV0001', 'HJPV0002'],
      col_labels: ['HJBV0001', 'HJBV0002', 'HJBV0003'],
      col_groups: ['溶藻弧菌', '副溶血弧菌', '溶藻弧菌'],
      assay_count: 6,
    }),
  }),
  getClientId: () => 'test-client-hm',
  onEvent: () => () => {},
}))

import HostMatrixTool from '../components/HostMatrixTool.vue'
import { summarizeMatrixOrientation, transposeMatrixCsv } from '../utils/matrixCsv'

describe('HostMatrixTool 矩阵方向识别、准确聚类文案与一键转置', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('summarizeMatrixOrientation 正确识别噬菌体行与宿主行', () => {
    const phageRows = 'Phage,HJBV0001,HJBV0002\nHJPV0001,3,0\nHJPV0002,0,4'
    const s1 = summarizeMatrixOrientation(phageRows)
    expect(s1).toMatchObject({ orientation: 'phage_rows', rowCount: 2, colCount: 2 })

    const hostRows = 'Host,Phage_1,Phage_2\nE. coli K12,3,0\nVibrio sp.,0,4'
    const s2 = summarizeMatrixOrientation(hostRows)
    expect(s2).toMatchObject({ orientation: 'host_rows', rowCount: 2, colCount: 2 })

    const generic = 'Item,C1,C2\nA,1,0\nB,0,2'
    const s3 = summarizeMatrixOrientation(generic)
    expect(s3).toMatchObject({ orientation: 'generic', rowCount: 2, colCount: 2 })
  })

  it('transposeMatrixCsv 正确转置 CSV/TSV 并支持往返无损还原', () => {
    const raw = 'Phage,HJBV0001,HJBV0002,HJBV0003\nHJPV0001,3,0,2\nHJPV0002,0,4,1'
    const once = transposeMatrixCsv(raw)
    expect(once).not.toBeNull()
    expect(once?.rowCount).toBe(3)
    expect(once?.colCount).toBe(2)
    expect(once?.csv).toBe(
      'Phage,HJPV0001,HJPV0002\nHJBV0001,3,0\nHJBV0002,0,4\nHJBV0003,2,1'
    )

    const twice = transposeMatrixCsv(once!.csv)
    expect(twice?.csv).toBe(raw)
  })

  it('HostMatrixTool 点击转置同步互换矩阵、聚类勾选态并暂存/恢复宿主分组', async () => {
    const wrapper = mount(HostMatrixTool, {
      global: { stubs: { StudioPreviewStage: true } },
    })
    await flushPromises()

    await wrapper.find('[data-testid="import-strain-matrix-btn"]').trigger('click')
    await flushPromises()

    // 导入的是 噬菌体行 x 宿主列
    expect(wrapper.find('[data-testid="matrix-orientation-hint"]').text()).toContain('噬菌体')
    expect(wrapper.find('[data-testid="matrix-orientation-hint"]').text()).toContain('2')
    expect(wrapper.find('[data-testid="matrix-orientation-hint"]').text()).toContain('3')

    const rowChk = wrapper.find('[data-testid="cluster-rows-checkbox"]')
    const colChk = wrapper.find('[data-testid="cluster-cols-checkbox"]')
    expect((rowChk.element as HTMLInputElement).checked).toBe(true)
    await colChk.setValue(false)
    expect((colChk.element as HTMLInputElement).checked).toBe(false)

    // 第一次转置：变为 宿主行 x 噬菌体列，聚类勾选态随数据维度同步互换
    await wrapper.find('[data-testid="transpose-matrix-btn"]').trigger('click')
    await flushPromises()
    expect((rowChk.element as HTMLInputElement).checked).toBe(false)
    expect((colChk.element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.text()).not.toContain('宿主物种分组：')
    const textarea = wrapper.find('textarea.neo-textarea')
    expect((textarea.element as HTMLTextAreaElement).value).toContain('HJBV0001,3,0')

    // 第二次转置：恢复原方向并恢复宿主物种分组
    await wrapper.find('[data-testid="transpose-matrix-btn"]').trigger('click')
    await flushPromises()
    expect((rowChk.element as HTMLInputElement).checked).toBe(true)
    expect((colChk.element as HTMLInputElement).checked).toBe(false)
    expect(wrapper.text()).toContain('宿主物种分组：')
    wrapper.unmount()
  })
})
