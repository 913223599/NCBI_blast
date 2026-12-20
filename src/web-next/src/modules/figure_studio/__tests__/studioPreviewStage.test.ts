import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

vi.mock('../../../bridge/electron-bridge', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}))

import StudioPreviewStage from '../components/StudioPreviewStage.vue'
import { buildFigureUrlQuery } from '../../phylo/core/FigurePreviewHelper'

describe('StudioPreviewStage 超大图安全预览与合成层隔离', () => {
  it('buildFigureUrlQuery 支持 max_dim 查询参数且忽略非法值', () => {
    expect(buildFigureUrlQuery({ inline: true, maxDim: 2400 })).toBe('?inline=1&max_dim=2400')
    expect(buildFigureUrlQuery({ inline: true, maxDim: 0 })).toBe('?inline=1')
    expect(buildFigureUrlQuery({ inline: true, cacheBust: 123, maxDim: 160 })).toBe('?inline=1&v=123&max_dim=160')
  })

  it('PNG 预览请求 max_dim=2400、缩略图请求 max_dim=160，状态栏保留原图真实尺寸', async () => {
    setActivePinia(createPinia())
    const wrapper = mount(StudioPreviewStage, {
      props: {
        result: {
          render_id: 'hm_large_1',
          tool_id: 'host_matrix',
          title: 'Large Host Matrix',
          created_at: 1700000000,
          figures: [
            {
              filename: 'host_matrix_dual_tree_heatmap.png',
              format: 'png',
              size_bytes: 905718,
              download_url: '/api/figure-studio/files/hm_large_1/host_matrix_dual_tree_heatmap.png',
              width: 9684,
              height: 6475,
            },
          ],
          metadata: { is_demo: false },
        },
      },
    })
    await flushPromises()

    const mainImg = wrapper.find('img.preview-img')
    expect(mainImg.exists()).toBe(true)
    expect(mainImg.attributes('src')).toContain('max_dim=2400')

    const thumbImg = wrapper.find('img.snap-thumb')
    expect(thumbImg.exists()).toBe(true)
    expect(thumbImg.attributes('src')).toContain('max_dim=160')

    const statusBar = wrapper.find('.stage-statusbar')
    expect(statusBar.text()).toContain('9684 x 6475 px')
    wrapper.unmount()
  })

  it('preview-img 禁用 will-change: transform 并在舞台容器启用合成层隔离', () => {
    const srcPath = resolve(__dirname, '../components/StudioPreviewStage.vue')
    const content = readFileSync(srcPath, 'utf-8')
    expect(content).not.toContain('will-change: transform')
    expect(content).toContain('isolation: isolate')
    expect(content).toContain('contain: layout paint')
  })
})
