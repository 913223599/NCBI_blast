import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { studioApi } from '../../modules/figure_studio/api/studioApi'
import type { StudioRenderResponse } from '../../modules/figure_studio/types/studio'
import StudioPreviewStage from '../../modules/figure_studio/components/StudioPreviewStage.vue'
import ViridicHeatmapTool from '../../modules/figure_studio/components/ViridicHeatmapTool.vue'
import GenomeMapTool from '../../modules/figure_studio/components/GenomeMapTool.vue'
import SyntenyRibbonTool from '../../modules/figure_studio/components/SyntenyRibbonTool.vue'
import DiversityWindowTool from '../../modules/figure_studio/components/DiversityWindowTool.vue'
import GeneNetworkTool from '../../modules/figure_studio/components/GeneNetworkTool.vue'
import HostMatrixTool from '../../modules/figure_studio/components/HostMatrixTool.vue'
import WorkspaceGenomeArchitecture from '../Analysis/modules/pan_genomics/components/WorkspaceGenomeArchitecture.vue'
import WorkspaceCocktailDeRedundancy from '../Analysis/modules/pan_genomics/components/WorkspaceCocktailDeRedundancy.vue'

function makeRenderResult(isDemo: boolean): StudioRenderResponse {
  return {
    render_id: 'RND_001',
    tool_id: 'viridic',
    title: 'Test Figure',
    created_at: 1700000000,
    figures: [
      {
        filename: 'fig.png',
        format: 'png',
        size_bytes: 2048,
        download_url: '/api/figure-studio/files/RND_001/fig.png',
      },
    ],
    metadata: isDemo ? { is_demo: true } : { is_demo: false },
  }
}

describe('Phase 0 W0.1 科研诚信去假数据与防静默 Demo 验证', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
    vi.spyOn(studioApi, 'getSources').mockResolvedValue({
      phylo_jobs: [],
      annotation_tasks: [],
      sample_presets: [],
    })
  })

  describe('WorkspaceGenomeArchitecture 真实坐标门控', () => {
    it('缺少真实物理坐标时不渲染假基因与假密度柱，而是展示明确空态提示', async () => {
      const wrapper = mount(WorkspaceGenomeArchitecture, {
        props: {
          sampleNames: { S1: 'Phage_A', S2: 'Phage_B' },
          selectedPair: ['S1', 'S2'],
          clusters: [
            {
              group_id: 'OG_001',
              presence_map: {
                S1: { locus_tag: 'S1_001', product: 'capsid protein', length_aa: 320 },
                S2: { locus_tag: 'S2_001', product: 'capsid protein', length_aa: 318, start: 0, end: 0 },
              },
            },
          ],
          tailProteins: [{ sample_id: 'S1', locus_tag: 'S1_tail', product: 'tail fiber', length_aa: 450 }],
          lysisProteins: [{ sample_id: 'S1', locus_tag: 'S1_lysis', product: 'endolysin', length_aa: 180 }],
        },
      })

      // 切换 Lysis 与 Defense 热点区，均不得出现写死的假基因
      const hotspotButtons = wrapper.findAll('.btn-hotspot')
      for (const btn of hotspotButtons) {
        await btn.trigger('click')
        const html = wrapper.html()
        expect(html).not.toContain('gp_holin')
        expect(html).not.toContain('gp_endo')
        expect(html).not.toContain('gp_spanin')
        expect(html).not.toContain('acr_01')
        expect(html).not.toContain('imm_02')
        expect(html).not.toContain('hyp_03')
      }

      // Layer 1 不应渲染写死的 <rect x="590" width="180"> 与虚假多边形
      expect(wrapper.find('rect[x="590"][width="180"]').exists()).toBe(false)
      expect(wrapper.findAll('polygon.gene-poly-block')).toHaveLength(0)

      // Layer 2 不应渲染写死的静态热力柱
      expect(wrapper.text()).not.toContain('Endolysin Cassette')
      expect(wrapper.text()).not.toContain('Replication Machinery')
      expect(wrapper.findAll('.density-bin-col')).toHaveLength(0)

      // 应展示真实坐标缺失空态提示
      expect(wrapper.find('[data-testid="arch-no-coords-empty"]').exists()).toBe(true)
    })

    it('提供真实物理坐标时可正常渲染基因多边形与蛋白热点', async () => {
      const wrapper = mount(WorkspaceGenomeArchitecture, {
        props: {
          sampleNames: { S1: 'Phage_A', S2: 'Phage_B' },
          selectedPair: ['S1', 'S2'],
          clusters: [
            {
              group_id: 'OG_001',
              presence_map: {
                S1: { locus_tag: 'S1_001', product: 'major capsid protein', start: 1000, end: 2400, strand: '+' },
                S2: { locus_tag: 'S2_001', product: 'major capsid protein', start: 1050, end: 2450, strand: '+' },
              },
            },
            {
              group_id: 'OG_002',
              presence_map: {
                S1: { locus_tag: 'S1_002', product: 'hypothetical protein', start: 5000, end: 6200, strand: '+' },
              },
            },
          ],
          tailProteins: [
            {
              sample_id: 'S1',
              locus_tag: 'S1_tail_real',
              product: 'receptor-binding tail fiber',
              start: 28500,
              end: 30200,
            } as any,
          ],
          lysisProteins: [
            {
              sample_id: 'S1',
              locus_tag: 'S1_endo_real',
              product: 'endolysin',
              start: 12100,
              end: 12900,
            } as any,
          ],
        },
      })

      expect(wrapper.find('[data-testid="arch-no-coords-empty"]').exists()).toBe(false)
      expect(wrapper.findAll('polygon.gene-poly-block').length).toBeGreaterThanOrEqual(4)
      expect(wrapper.text()).toContain('S1_tail_real')

      const lysisBtn = wrapper.findAll('.hotspot-group [role="tab"]').find((b) => b.text().includes('Lysis'))
      expect(lysisBtn).toBeDefined()
      await lysisBtn!.trigger('click')
      expect(wrapper.text()).toContain('S1_endo_real')
      expect(wrapper.text()).not.toContain('gp_holin')
    })
  })

  describe('WorkspaceCocktailDeRedundancy 透明证据摘要', () => {
    it('不再出现硬编码的 94% 置信度文案，展示基于 kpis 的透明证据摘要', () => {
      const wrapper = mount(WorkspaceCocktailDeRedundancy, {
        props: {
          sampleNames: { S1: 'Phage_1', S2: 'Phage_2', S3: 'Phage_3' },
          selectedPair: null,
          aniMatrix: {
            S1: { S1: 100, S2: 99.1, S3: 72.0 },
            S2: { S1: 99.1, S2: 100, S3: 72.0 },
            S3: { S1: 72.0, S2: 72.0, S3: 100 },
          },
          tailMatrix: {
            S1: { S1: 100, S2: 99.0, S3: 40.0 },
            S2: { S1: 99.0, S2: 100, S3: 40.0 },
            S3: { S1: 40.0, S2: 40.0, S3: 100 },
          },
          lifestyles: [
            { sample_id: 'S1', lifestyle: 'Lytic', is_safe_for_therapy: true, safety_status: 'safe' },
            { sample_id: 'S2', lifestyle: 'Lytic', is_safe_for_therapy: true, safety_status: 'safe' },
            { sample_id: 'S3', lifestyle: 'Temperate', is_safe_for_therapy: false, safety_status: 'risk' },
          ],
          clusters: [],
        },
      })

      expect(wrapper.text()).not.toContain('94%')
      expect(wrapper.text()).not.toContain('算法决策置信度: 高')
      const pill = wrapper.find('.confidence-pill')
      expect(pill.exists()).toBe(true)
      expect(pill.text()).toContain('3')
      expect(pill.text()).toContain('67%')
    })
  })

  describe('Figure Studio 6 大工具防静默 Demo 与演示水印', () => {
    it('StudioPreviewStage 仅在 metadata.is_demo === true 时显示演示水印', () => {
      const demoStage = mount(StudioPreviewStage, {
        props: { result: makeRenderResult(true), loading: false },
      })
      const wm = demoStage.find('[data-testid="studio-demo-watermark"]')
      expect(wm.exists()).toBe(true)
      expect(wm.text()).toContain('DEMO')

      const realStage = mount(StudioPreviewStage, {
        props: { result: makeRenderResult(false), loading: false },
      })
      expect(realStage.find('[data-testid="studio-demo-watermark"]').exists()).toBe(false)

      const emptyStage = mount(StudioPreviewStage, {
        props: { result: null, loading: false },
      })
      expect(emptyStage.find('[data-testid="studio-demo-watermark"]').exists()).toBe(false)
    })

    it('ViridicHeatmapTool 无真实数据时禁用主渲染，仅点击加载演示数据时传 use_demo: true', async () => {
      const spy = vi.spyOn(studioApi, 'renderViridic').mockResolvedValue(makeRenderResult(true))
      const wrapper = mount(ViridicHeatmapTool)
      await flushPromises()

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)
    })

    it('ViridicHeatmapTool 支持按数据源矩阵规模选择数据条目数并透传 max_items', async () => {
      vi.spyOn(studioApi, 'getSources').mockResolvedValue({
        phylo_jobs: [
          {
            job_id: 'phylo_16',
            title: 'Phylo 16',
            status: 'completed',
            leaf_count: 16,
            has_ani_matrix: true,
            matrix_label_count: 16,
            top_hits_count: 40,
            has_newick: true,
            created_at: 1700000000,
          },
        ],
        annotation_tasks: [],
        sample_presets: [],
      })
      const spy = vi.spyOn(studioApi, 'renderViridic').mockResolvedValue(makeRenderResult(false))
      const wrapper = mount(ViridicHeatmapTool)
      await flushPromises()

      const select = wrapper.find('[data-testid="viridic-item-count"]')
      expect(select.exists()).toBe(true)
      const optionValues = select
        .findAll('option')
        .map((opt) => Number((opt.element as HTMLOptionElement).value))
      expect(optionValues).toContain(0)
      expect(optionValues).toContain(2)
      expect(optionValues).toContain(16)

      await select.setValue('6')
      await wrapper.find('button.btn-primary').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.max_items).toBe(6)
    })

    it('GenomeMapTool 无真实数据时禁用主渲染，仅点击加载演示数据时传 use_demo: true', async () => {
      const spy = vi.spyOn(studioApi, 'renderGenomeMap').mockResolvedValue(makeRenderResult(true))
      const wrapper = mount(GenomeMapTool)
      await flushPromises()

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)
    })

    it('SyntenyRibbonTool 少于 2 个真实任务时禁用主渲染，仅点击加载演示数据时传 use_demo: true', async () => {
      const spy = vi.spyOn(studioApi, 'renderSynteny').mockResolvedValue(makeRenderResult(true))
      const wrapper = mount(SyntenyRibbonTool)
      await flushPromises()

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)
    })

    it('DiversityWindowTool 无真实数据时禁用主渲染，填入 FASTA 后可非 demo 渲染', async () => {
      const spy = vi.spyOn(studioApi, 'renderDiversity').mockResolvedValue(makeRenderResult(false))
      const wrapper = mount(DiversityWindowTool)
      await flushPromises()

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)

      await wrapper.find('textarea.neo-textarea').setValue('>Strain_1\nATGCATGCATGC\n>Strain_2\nATGCTTGCATGC')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(false)
      await submitBtn.trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(2)
      expect(spy.mock.calls[1]?.[0]?.use_demo).toBe(false)
    })

    it('GeneNetworkTool 无真实数据时禁用主渲染，仅点击加载演示数据时传 use_demo: true', async () => {
      const spy = vi.spyOn(studioApi, 'renderNetwork').mockResolvedValue(makeRenderResult(true))
      const wrapper = mount(GeneNetworkTool)
      await flushPromises()

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)
    })

    it('HostMatrixTool 默认矩阵为空且主渲染禁用，填入真实 CSV 后方可非 demo 渲染', async () => {
      const spy = vi.spyOn(studioApi, 'renderHostMatrix').mockResolvedValue(makeRenderResult(true))
      const wrapper = mount(HostMatrixTool)
      await flushPromises()

      const textarea = wrapper.find('textarea.neo-textarea')
      expect((textarea.element as HTMLTextAreaElement).value).toBe('')

      const submitBtn = wrapper.find('button.btn-primary')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(true)
      await submitBtn.trigger('click')
      expect(spy).not.toHaveBeenCalled()

      await wrapper.find('button.btn-link').trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(1)
      expect(spy.mock.calls[0]?.[0]?.use_demo).toBe(true)

      await textarea.setValue('Host,Phage1\nE.coli,95')
      expect((submitBtn.element as HTMLButtonElement).disabled).toBe(false)
      await submitBtn.trigger('click')
      await flushPromises()
      expect(spy).toHaveBeenCalledTimes(2)
      expect(spy.mock.calls[1]?.[0]?.use_demo).toBe(false)
    })
  })
})
