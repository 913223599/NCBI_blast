import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import AnnotationResults from '../Analysis/modules/annotation/components/AnnotationResults.vue'
import AnnotationSetup from '../Analysis/modules/annotation/components/AnnotationSetup.vue'
import type { AnnotationRunParams, AnnotationTaskItem } from '../Analysis/modules/annotation/types'
import PhageDiscoveryResults from '../Analysis/modules/phage_discovery/components/PhageDiscoveryResults.vue'
import type { PhageScanResultPayload, PhageTaskRecord } from '../Analysis/modules/phage_discovery/types'
import StructureResults from '../Analysis/modules/phage_structure/components/StructureResults.vue'
import type { PhageStructureResult, StructureTaskHistoryItem } from '../Analysis/modules/phage_structure/types'
import AssemblyResults from '../Assembly/components/AssemblyResults.vue'
import type { AssemblyResultData, AssemblyTaskItem } from '../Assembly/types'

const { mockDownloadFileFromUrl, mockDownloadFileFromText } = vi.hoisted(() => ({
  mockDownloadFileFromUrl: vi.fn().mockResolvedValue(undefined),
  mockDownloadFileFromText: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('../../utils/fileDownloader', () => ({
  downloadFileFromUrl: mockDownloadFileFromUrl,
  downloadFileFromText: mockDownloadFileFromText,
}))

function createBaseTask(overrides: Partial<AnnotationTaskItem> = {}): AnnotationTaskItem {
  return {
    task_id: 'anno_p1_test',
    task_name: 'Phage_Phase1_Sample',
    sample_type: 'PHAGE',
    engine: 'pharokka',
    status: 'completed',
    progress: 100,
    current_step: '完成',
    created_at: '2026-11-30T00:00:00Z',
    updated_at: '2026-11-30T00:01:00Z',
    summary: {
      total_length: 48502,
      num_contigs: 1,
      gc_content: 49.8,
      cds_count: 68,
      trna_count: 2,
      rrna_count: 0,
      tmrna_count: 1,
      crispr_count: 0,
      other_count: 3,
      total_features: 71,
      coding_density_pct: 91.2,
      avg_gene_length: 650,
    },
    features: [],
    ...overrides,
  }
}

describe('Phase 1 W1.3 AnnotationResults 扩展徽章与防御/边界审计展示', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('1. 渲染生活史治疗安全徽章、CheckV 质量完整度徽章与密码表提示', () => {
    const task = createBaseTask({
      summary: {
        total_length: 48502,
        num_contigs: 1,
        gc_content: 49.8,
        cds_count: 68,
        trna_count: 2,
        rrna_count: 0,
        tmrna_count: 1,
        crispr_count: 0,
        other_count: 3,
        total_features: 71,
        coding_density_pct: 91.2,
        avg_gene_length: 650,
        genetic_code_used: 4,
        genetic_code_auto_selected: true,
        lifestyle: 'Lytic',
        is_safe_for_therapy: true,
        checkv_quality: 'Complete',
        checkv_completeness: 100,
      },
    })

    const wrapper = mount(AnnotationResults, {
      props: { task },
    })

    const badgeText = wrapper.text()
    expect(badgeText).toContain('Lytic')
    expect(badgeText).toContain('治疗安全')
    expect(badgeText).toContain('Complete')
    expect(badgeText).toContain('100%')
    expect(badgeText).toContain('Table 4')
  })

  it('2. 展示抗防御系统区域、覆盖度百分比及边界命中提示', async () => {
    const task = createBaseTask({
      safety_audit: {
        safety_passed: true,
        anti_crispr_status: 'Detected (1 high-confidence Acr genes)',
        risk_warnings: [],
        amr_genes: [
          {
            cds_id: 'PHG_00010',
            target_id: 'ARO:30001',
            identity: 88.5,
            evalue: '1e-45',
            bitscore: 210,
            query_coverage: 92.4,
            subject_coverage: 95.1,
            description: 'beta-lactamase family',
          },
        ],
        virulent_factors: [],
        anti_crispr_genes: [],
        anti_defense_systems: [
          {
            cds_id: 'PHG_00012',
            hmm_name: 'AcrIIA4',
            library: 'dbapis',
            evalue: '1.2e-20',
            bitscore: 98.4,
            category: 'anti_defense',
          },
        ],
        borderline_hits: [
          {
            cds_id: 'PHG_00025',
            target_id: 'VF_0099',
            identity: 42.3,
            evalue: '3.4e-11',
            bitscore: 64.0,
            query_coverage: 48.5,
            subject_coverage: 39.2,
            confidence_tier: 'borderline',
            description: 'putative hemolysin-like domain',
          },
        ],
      },
    })

    const wrapper = mount(AnnotationResults, {
      props: { task },
    })

    const antiDefenseSection = wrapper.find('[data-testid="anti-defense-section"]')
    expect(antiDefenseSection.exists()).toBe(true)
    expect(antiDefenseSection.text()).toContain('AcrIIA4')
    expect(antiDefenseSection.text()).toContain('PHG_00012')

    const borderlineSection = wrapper.find('[data-testid="borderline-hits-section"]')
    expect(borderlineSection.exists()).toBe(true)
    expect(borderlineSection.text()).toContain('PHG_00025')
    expect(borderlineSection.text()).toContain('48.5%')
    expect(borderlineSection.text()).toContain('39.2%')
    expect(borderlineSection.text()).toContain('边界')

    // 展开详细安全审计面板后，常规命中的覆盖度百分比也应展示
    const toggleBtn = wrapper.find('.safety-summary-badges button')
    expect(toggleBtn.exists()).toBe(true)
    await toggleBtn.trigger('click')
    expect(wrapper.text()).toContain('92.4%')
    expect(wrapper.text()).toContain('95.1%')
  })

  it('3. 纯细菌样本仍然隐藏尾部结构预测按钮', () => {
    const bacteriaTask = createBaseTask({
      sample_type: 'BACTERIA',
      engine: 'prokka',
    })
    const wrapper = mount(AnnotationResults, {
      props: { task: bacteriaTask },
    })

    expect(wrapper.find('.structure-btn').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('尾部形态与结构预测')
  })

  it('4. AnnotationSetup 支持 Code 15 与 CheckV / DefenseFinder / 自动密码子 / dnaapler 开关透传', async () => {
    const wrapper = mount(AnnotationSetup, {
      props: {
        isRunning: false,
        initialFasta: '>phage_demo\n' + 'ATGCGATAGCTAGCTA'.repeat(10),
        initialName: 'Code15_Phage',
        initialSampleType: 'PHAGE',
      },
      global: {
        stubs: {
          ContigSelector: true,
        },
      },
    })

    // 展开高级参数并选择 Code 15 及 Phase 1 开关
    await wrapper.find('.toggle-advanced-btn').trigger('click')
    const selects = wrapper.findAll('select')
    const gcSelect = selects.find((s) => s.html().includes('Code 15'))
    expect(gcSelect).toBeDefined()
    await gcSelect!.setValue('15')

    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    const findCheckbox = (keyword: string) =>
      checkboxes.find((cb) => cb.element.parentElement?.textContent?.includes(keyword))

    const autoGcBox = findCheckbox('自动评估')
    const dnaaplerBox = findCheckbox('dnaapler')
    const checkvBox = findCheckbox('CheckV')
    const defenseBox = findCheckbox('DefenseFinder')
    expect(autoGcBox && dnaaplerBox && checkvBox && defenseBox).toBeTruthy()

    await autoGcBox!.setValue(true)
    await dnaaplerBox!.setValue(true)
    await checkvBox!.setValue(false)
    await defenseBox!.setValue(true)

    await wrapper.find('.submit-btn').trigger('click')
    const emitted = wrapper.emitted('run')
    expect(emitted).toBeTruthy()
    const payload = emitted![0]![0] as AnnotationRunParams
    expect(payload.genetic_code).toBe(15)
    expect(payload.auto_select_genetic_code).toBe(true)
    expect(payload.enable_dnaapler).toBe(true)
    expect(payload.enable_checkv).toBe(false)
    expect(payload.enable_defense_scan).toBe(true)
  })

  it('5. StructureResults、PhageDiscoveryResults 与 AssemblyResults 展示 CheckV / attL-attR / 报告导出闭环', async () => {
    const structTask: StructureTaskHistoryItem = {
      task_id: 'struct_p1',
      task_name: 'Struct_P1',
      source_mode: 'file',
      status: 'completed',
      progress: 100,
      created_at: '2026-11-30 12:00:00',
    }
    const structRes: PhageStructureResult = {
      task_id: 'struct_p1',
      task_name: 'Struct_P1',
      created_at: '2026-11-30 12:00:00',
      source_mode: 'file',
      elapsed_sec: 1.5,
      total_bp: 45000,
      contig_count: 1,
      primary_prediction: {
        morphotype_code: 'Siphoviridae-like',
        morphotype_label_cn: '长尾噬菌体样',
        tail_feature_tag: '长柔性尾',
        confidence: 0.92,
        class_scores: { 'Siphoviridae-like': 8.5 },
        decision_basis: '规则融合',
        lifestyle_hint: 'Lytic',
        estimated_tail_length_nm: 140,
        estimated_tail_range_nm: [120, 160],
        evidence_chain: [],
        warnings: [],
      },
      contigs: [
        {
          contig_id: 'phage_c1',
          length_bp: 45000,
          gc_percent: 48.2,
          total_orfs: 60,
          hmm_matched_orfs: 35,
          genetic_code_used: 15,
          completeness: {
            status: 'high_quality',
            score: 0.96,
            checkv_quality: 'High-quality',
            checkv_completeness: 96.2,
            checkv_contamination: 1.5,
            checkv_source: 'checkv',
          },
          prediction: {
            morphotype_code: 'Siphoviridae-like',
            morphotype_label_cn: '长尾噬菌体样',
            tail_feature_tag: '长柔性尾',
            confidence: 0.92,
            class_scores: { 'Siphoviridae-like': 8.5 },
            decision_basis: '规则融合',
            lifestyle_hint: 'Lytic',
            estimated_tail_length_nm: 140,
            estimated_tail_range_nm: [120, 160],
            evidence_chain: [],
            warnings: [],
          },
          connector_profile: {
            type_hint: 'Type_1_Sipho_Myo',
            type_label_cn: '长尾连接器',
            portal_count: 1,
            ad1_count: 0,
            ad2_count: 0,
            ad3_count: 0,
            hc1_count: 0,
            hc2_count: 0,
            hc3_count: 0,
            neck1_count: 0,
            tail_terminator_count: 1,
            collar_podo_count: 0,
            general_connector_count: 0,
          },
          module_matrix: {
            head_packaging_count: 3,
            connector_count: 1,
            tail_sheath_count: 0,
            tail_tube_count: 1,
            major_tail_count: 1,
            tail_assembly_chaperone_count: 1,
            tape_measure_count: 1,
            tail_tubular_ab_count: 0,
            internal_virion_count: 0,
            tail_needle_count: 0,
            baseplate_count: 0,
            tail_fiber_rbp_count: 1,
            lysis_count: 1,
            integrase_count: 0,
            non_tailed_marker_count: 0,
            t6ss_confounder_count: 0,
          },
          ptf_tail_protein_count: 2,
          ptf_tail_clusters: [],
          tmp_analyses: [],
          structural_proteins: [],
        },
      ],
      summary: {},
      files: {},
    }
    const structWrapper = mount(StructureResults, {
      props: { task: structTask, result: structRes, isLoading: false },
      global: {
        stubs: {
          TailMorphotypeDiagram: true,
          TmpRulerChart: true,
          StructuralOperonTrack: true,
          Protein3DViewerModal: true,
        },
      },
    })
    const structCheckv = structWrapper.find('[data-testid="structure-checkv-badge"]')
    expect(structCheckv.exists()).toBe(true)
    expect(structCheckv.text()).toContain('High-quality')
    expect(structCheckv.text()).toContain('96.2%')

    const discoveryTask: PhageTaskRecord = {
      task_id: 'pd_p1',
      task_name: 'PD_P1',
      model_id: 'unified',
      model_version: 'Unified V4',
      device: 'cpu',
      apply_protein_gate: false,
      status: 'completed',
      progress: 100,
      current_step: '完成',
      created_at: '2026-11-30 12:00:00',
      updated_at: '2026-11-30 12:01:00',
      summary: {},
      files: {},
      result_path: '',
    }
    const discoveryRes: PhageScanResultPayload = {
      task_id: 'pd_p1',
      task_name: 'PD_P1',
      summary: {
        contig_count: 1,
        total_bp: 120000,
        total_windows: 600,
        raw_region_count: 1,
        region_count: 1,
        rejected_count: 0,
        total_prophage_bp: 42000,
        prophage_fraction_pct: 35.0,
        model_id: 'unified',
        model_version: 'V4',
        model_label: 'Unified',
        device_used: 'cpu',
        apply_protein_gate: false,
        timings_sec: { total_sec: 2.1 },
      },
      contigs: [],
      regions: [
        {
          index: 1,
          region_id: 'PROPHAGE_01',
          contig_id: 'chr1',
          start_bp: 10000,
          end_bp: 52000,
          start_1based: 10001,
          end_1based: 52000,
          length_bp: 42000,
          peak_score: 0.98,
          mean_score: 0.91,
          window_count: 210,
          gc_percent: 49.5,
          orf_count: 55,
          completeness_key: 'high',
          completeness_label: 'High',
          gate_decision: 'pass',
          gate_tier: 'T1',
          hallmark_hits: 5,
          non_amg_hits: 10,
          transposase_hits: 0,
          amg_hits: 0,
          matched_titles: [],
          profile: [],
          gbk_file: 'r1.gbk',
          checkv: {
            checkv_quality: 'Complete',
            completeness: 100,
            contamination: 0,
          },
          att_site: {
            found: true,
            motif: 'attL_attR_18bp',
          },
        },
      ],
      rejected_candidates: [],
      files: {},
    }
    const discoveryWrapper = mount(PhageDiscoveryResults, {
      props: {
        task: discoveryTask,
        result: discoveryRes,
        isLoading: false,
        overlayData: null,
        isOverlayLoading: false,
      },
      global: {
        stubs: {
          PhageOverlayMap: true,
        },
      },
    })
    expect(discoveryWrapper.find('[data-testid="region-checkv-badge"]').text()).toContain('Complete')
    expect(discoveryWrapper.find('[data-testid="region-att-badge"]').text()).toContain('attL_attR_18bp')

    const asmTask: AssemblyTaskItem = {
      id: 'asm_p1',
      name: 'Asm_Phage_01',
      status: 'completed',
      progress: 100,
      created_at: 1732920000,
      updated_at: 1732920100,
    }
    const asmRes: AssemblyResultData = {
      task_id: 'asm_p1',
      name: 'Asm_Phage_01',
      status: 'completed',
      fasta_exists: true,
      stats: {
        total_length: 48500,
        contigs: 1,
        n50: 48500,
        gc_percent: 50.1,
        avg_depth: 120.0,
        is_circular: true,
      },
      checkv: {
        quality: 'Complete',
        completeness: 100,
        contamination: 0,
        viral_genes: 58,
        host_genes: 0,
        miuvig_quality: 'High-quality',
      },
    }
    mockDownloadFileFromUrl.mockClear()
    const asmWrapper = mount(AssemblyResults, {
      props: { task: asmTask, result: asmRes },
    })
    const banner = asmWrapper.find('[data-testid="assembly-checkv-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain('Complete')
    expect(banner.text()).toContain('100%')
    expect(banner.text()).toContain('58 / 0')

    await asmWrapper.find('[data-testid="assembly-export-report-btn"]').trigger('click')
    expect(mockDownloadFileFromUrl).toHaveBeenCalledWith(
      '/api/assembly/report/asm_p1/export?format=html',
      'Asm_Phage_01_assembly_report.html'
    )
  })
})
