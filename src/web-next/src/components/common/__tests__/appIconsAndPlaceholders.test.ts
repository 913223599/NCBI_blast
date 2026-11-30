import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { resolve } from 'node:path'
import { ref } from 'vue'
import AppIcon, { APP_ICON_NAMES } from '../AppIcon.vue'
import UniversalUpload from '../UniversalUpload.vue'
import BaseButton from '../../ui/BaseButton.vue'
import StatisticsPanel from '../../strain/StatisticsPanel.vue'
import StrainToolbar from '../../strain/StrainToolbar.vue'
import SamplePositionBanner from '../../strain/SamplePositionBanner.vue'

function collectVueFiles(dir: string): string[] {
  const results: string[] = []
  for (const entry of readdirSync(dir)) {
    const fullPath = resolve(dir, entry)
    if (statSync(fullPath).isDirectory()) {
      results.push(...collectVueFiles(fullPath))
    } else if (entry.endsWith('.vue')) {
      results.push(fullPath)
    }
  }
  return results
}

describe('AppIcon 图标集与样本库组件占位守卫', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('APP_ICON_NAMES 中每个图标都应通过 AppIcon 渲染有效 <svg aria-hidden="true">', () => {
    expect(APP_ICON_NAMES.length).toBeGreaterThan(0)
    for (const name of APP_ICON_NAMES) {
      const wrapper = mount(AppIcon, {
        props: { name },
      })
      const svg = wrapper.find('svg')
      expect(svg.exists(), `图标 ${name} 未渲染 svg`).toBe(true)
      expect(svg.attributes('aria-hidden')).toBe('true')
      expect(svg.findAll('path, circle, rect, line, polyline, polygon').length).toBeGreaterThan(0)
      wrapper.unmount()
    }
  })

  it('UniversalUpload 在 fasta / tree / all 模式下均应渲染矢量 SVG 且无空 upload-icon', () => {
    const modes = ['fasta', 'tree', 'all'] as const
    for (const type of modes) {
      const wrapper = mount(UniversalUpload, {
        props: { type },
      })
      const uploadIcon = wrapper.find('.upload-icon')
      expect(uploadIcon.exists()).toBe(true)
      const svg = uploadIcon.find('svg')
      expect(svg.exists(), `UniversalUpload type=${type} 缺少 svg`).toBe(true)
      expect(svg.attributes('aria-hidden')).toBe('true')
      wrapper.unmount()
    }
  })

  it('BaseButton 传入合法 icon name 时应渲染矢量 SVG', () => {
    const wrapper = mount(BaseButton, {
      props: { icon: 'download' },
      slots: { default: '导出' },
    })
    const svg = wrapper.find('.icon svg')
    expect(svg.exists()).toBe(true)
    expect(svg.attributes('aria-hidden')).toBe('true')
    expect(wrapper.find('button').attributes('type')).toBe('button')
    wrapper.unmount()
  })

  it('StatisticsPanel、StrainToolbar、SamplePositionBanner 应渲染 SVG 图标且无定位汉字占位', () => {
    const statsWrapper = mount(StatisticsPanel)
    const statSvgs = statsWrapper.findAll('.stat-icon svg')
    expect(statSvgs).toHaveLength(4)
    for (const svg of statSvgs) {
      expect(svg.attributes('aria-hidden')).toBe('true')
    }
    statsWrapper.unmount()

    const toolbarWrapper = mount(StrainToolbar, {
      global: {
        provide: {
          activePanel: ref<'import' | 'filter' | 'history'>('import'),
          isSidebarOpen: ref(true),
        },
      },
    })
    const toolBtnSvgs = toolbarWrapper.findAll('.tool-btn svg')
    expect(toolBtnSvgs).toHaveLength(3)
    const actionBtnSvgs = toolbarWrapper.findAll('.toolbar-actions button svg')
    expect(actionBtnSvgs).toHaveLength(2)
    toolbarWrapper.unmount()

    const bannerWrapper = mount(SamplePositionBanner, {
      props: {
        path: 'Freezer-01 -> Shelf-1 -> Box-A',
        label: '位置：A1',
      },
    })
    const posIcon = bannerWrapper.find('.position-icon')
    expect(posIcon.exists()).toBe(true)
    expect(posIcon.find('svg').exists()).toBe(true)
    expect(posIcon.text()).not.toContain('定位')
    expect(bannerWrapper.text()).not.toContain('定位')
    bannerWrapper.unmount()
  })

  it('源码守卫：strain 目录下全部 .vue 文件不应包含空图标占位或图标文字占位', () => {
    const strainDir = resolve(__dirname, '../../strain')
    const vueFiles = collectVueFiles(strainDir)
    expect(vueFiles.length).toBeGreaterThan(0)

    const emptyIconPattern = /<(?:span|div|i)\b[^>]*class="[^"]*icon[^"]*"[^>]*>\s*<\/(?:span|div|i)>/g
    const textIconPattern = /<(?:span|div|i)\b[^>]*class="[^"]*icon[^"]*"[^>]*>\s*(?:定位|编辑|查看|删除)\s*<\/(?:span|div|i)>/g

    const violations: string[] = []
    for (const filePath of vueFiles) {
      const source = readFileSync(filePath, 'utf-8')
      const emptyMatches = source.match(emptyIconPattern)
      if (emptyMatches) {
        violations.push(`${filePath}: 存在空图标容器 ${emptyMatches.join(', ')}`)
      }
      const textMatches = source.match(textIconPattern)
      if (textMatches) {
        violations.push(`${filePath}: 存在图标文字占位 ${textMatches.join(', ')}`)
      }
    }

    expect(violations).toEqual([])
  })
})
