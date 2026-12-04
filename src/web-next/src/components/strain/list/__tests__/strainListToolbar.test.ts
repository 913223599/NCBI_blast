import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import StrainListToolbar from '../StrainListToolbar.vue'

function mountToolbar(busy: boolean) {
  return mount(StrainListToolbar, {
    props: {
      selectedCount: 2,
      totalCount: 10,
      filteredCount: 10,
      isAllSelected: false,
      showAdvancedSearch: false,
      activeFilterCount: 0,
      busy,
    },
  })
}

describe('StrainListToolbar 删除等待状态', () => {
  it('空闲时展示常规文案并允许批量删除', () => {
    const wrapper = mountToolbar(false)
    const button = wrapper.get('[data-testid="strain-batch-delete-btn"]')

    expect(button.text()).toContain('批量删除')
    expect(button.attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.btn-spinner').exists()).toBe(false)
  })

  it('删除进行中时展示旋转动画与进行中文案并禁用按钮', () => {
    const wrapper = mountToolbar(true)
    const button = wrapper.get('[data-testid="strain-batch-delete-btn"]')

    expect(button.text()).toContain('删除中...')
    expect(button.attributes('disabled')).toBeDefined()
    expect(wrapper.find('.btn-spinner').exists()).toBe(true)
  })
})
