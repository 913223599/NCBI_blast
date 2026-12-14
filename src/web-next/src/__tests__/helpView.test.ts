import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { mockGetHelpStructure, mockGetHelpContent } = vi.hoisted(() => ({
  mockGetHelpStructure: vi.fn(),
  mockGetHelpContent: vi.fn(),
}))

vi.mock('../bridge', () => ({
  getBridge: () => ({
    get_help_structure: mockGetHelpStructure,
    get_help_content: mockGetHelpContent,
  }),
}))

import { useAppStore } from '../stores/app'
import HelpView from '../views/HelpView.vue'

describe('HelpView 双语帮助加载与切换', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mockGetHelpStructure.mockImplementation(async (lang?: string) => {
      if (lang === 'en_US') {
        return [
          {
            category: 'Getting Started',
            topics: [
              { id: 'quick_start', title: 'Quick Start' },
              { id: 'cloud_database_and_sync', title: 'Cloud Database & Sync' },
            ],
          },
        ]
      }
      return [
        {
          category: '入门与环境',
          topics: [
            { id: 'quick_start', title: '快速入门' },
            { id: 'cloud_database_and_sync', title: '云端数据库与多端同步' },
          ],
        },
      ]
    })
    mockGetHelpContent.mockImplementation(async (topicId: string, lang?: string) => ({
      content:
        lang === 'en_US'
          ? `# English ${topicId}\n\n## Section A\n\nEnglish body.\n\n## Section B\n\nDetails.`
          : `# 中文 ${topicId}\n\n## 第一节\n\n中文正文。\n\n## 第二节\n\n详细说明。`,
    }))
  })

  it('挂载按当前语言加载目录与正文，切换语言后自动热重载并保持当前主题', async () => {
    const appStore = useAppStore()
    appStore.locale = 'zh_CN'
    const wrapper = mount(HelpView)
    await flushPromises()

    expect(mockGetHelpStructure).toHaveBeenLastCalledWith('zh_CN')
    expect(mockGetHelpContent).toHaveBeenLastCalledWith('quick_start', 'zh_CN')
    expect(wrapper.text()).toContain('快速入门')
    expect(wrapper.text()).toContain('中文正文')

    // 切换到第二个主题
    const topicBtns = wrapper.findAll('.topic-item')
    await topicBtns[1]!.trigger('click')
    await flushPromises()
    expect(mockGetHelpContent).toHaveBeenLastCalledWith('cloud_database_and_sync', 'zh_CN')

    // 切换全局语言到 en_US，应保持 cloud_database_and_sync 并热重载英文目录与英文正文
    appStore.locale = 'en_US'
    await flushPromises()

    expect(mockGetHelpStructure).toHaveBeenLastCalledWith('en_US')
    expect(mockGetHelpContent).toHaveBeenLastCalledWith('cloud_database_and_sync', 'en_US')
    expect(wrapper.text()).toContain('Cloud Database & Sync')
    expect(wrapper.text()).toContain('English body.')
    wrapper.unmount()
  })
})
