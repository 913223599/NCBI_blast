import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import OperationOverlay from '../OperationOverlay.vue'

describe('OperationOverlay 长耗时操作等待遮罩', () => {
  it('可见时渲染旋转动画与进度文案', () => {
    const wrapper = mount(OperationOverlay, {
      props: {
        visible: true,
        title: '正在删除记录',
        detail: '正在同步清理在线共享表格，等待远端返回…',
      },
    })

    const overlay = wrapper.get('[data-testid="operation-overlay"]')
    expect(overlay.attributes('aria-busy')).toBe('true')
    expect(overlay.text()).toContain('正在删除记录')
    expect(overlay.text()).toContain('等待远端返回')
    expect(wrapper.find('.op-spinner').exists()).toBe(true)
  })

  it('不可见时不渲染任何内容', () => {
    const wrapper = mount(OperationOverlay, {
      props: { visible: false },
    })

    expect(wrapper.find('[data-testid="operation-overlay"]').exists()).toBe(false)
  })
})
