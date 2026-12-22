import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import AnalysisWorkbenchShell from '../../../../../components/workbench/AnalysisWorkbenchShell.vue'

describe('AnalysisWorkbenchShell 侧栏头部防折行布局', () => {
  it('窄侧栏且包含排队徽章与长按钮文本时，标题与操作区应分离包裹以便优雅换行', () => {
    const wrapper = mount(AnalysisWorkbenchShell, {
      props: {
        sidebarTitle: '结构与尾型记录',
        sidebarWidth: 276,
        queueCount: 1,
        queueCountText: '1 队列中',
        newButtonLabel: '新建',
        viewState: 'running',
        compact: true,
      },
    })

    const title = wrapper.find('.wb-sidebar-title')
    const titleText = wrapper.find('.wb-sidebar-title-text')
    const actions = wrapper.find('.wb-sidebar-actions')

    expect(title.exists()).toBe(true)
    expect(titleText.text()).toBe('结构与尾型记录')
    expect(actions.exists()).toBe(true)
    // 队列徽章位于操作区内，不与标题文本在同一窄弹性行内强行挤压标题
    expect(title.find('.queue-counter-tag').exists()).toBe(false)
    expect(actions.find('.queue-counter-tag').text()).toBe('1 队列中')
    expect(actions.find('.new-task-btn').text()).toContain('新建')
  })
})
