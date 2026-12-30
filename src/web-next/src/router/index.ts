/**
 * Vue Router 配置
 * 按科研工作流阶段划分正式路由与二级子路由，并保持全部历史路径无损重定向兼容。
 */
import { createRouter, createWebHashHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    titleKey?: string
    stage?: string
    stageKey?: string
    icon?: string
    hubTool?: string
  }
}

export const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'dashboard',
    component: () => import('../views/DashboardView.vue'),
    meta: {
      title: '仪表盘',
      titleKey: 'nav.dashboard',
      stage: '工作台',
      stageKey: 'nav.stage.workbench',
      icon: 'dashboard',
    },
  },

  // 1. 序列与比对阶段
  {
    path: '/sequence/blast',
    name: 'blast',
    component: () => import('../views/BlastView.vue'),
    meta: {
      title: 'BLAST 分析',
      titleKey: 'nav.blast',
      stage: '序列与比对',
      stageKey: 'nav.stage.sequence',
      icon: 'blast',
    },
  },
  {
    path: '/sequence/sanger',
    name: 'sequence_sanger',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: 'Sanger 测序峰图分析与突变检测',
      titleKey: 'analysis.tool.sanger_trace.title',
      stage: '序列与比对',
      stageKey: 'nav.stage.sequence',
      hubTool: 'sanger_trace',
      icon: 'analysis',
    },
  },

  // 2. 基因组与注释阶段
  {
    path: '/genome/assembly',
    name: 'assembly',
    component: () => import('../views/AssemblyView.vue'),
    meta: {
      title: '基因组拼接',
      titleKey: 'nav.assembly',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      icon: 'assembly',
    },
  },
  {
    path: '/analysis',
    name: 'analysis',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '组装分析',
      titleKey: 'nav.analysis',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      icon: 'analysis',
    },
  },
  {
    path: '/genome/annotation',
    name: 'genome_annotation',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '全基因组结构与功能注释',
      titleKey: 'analysis.tool.annotation.title',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      hubTool: 'annotation',
      icon: 'analysis',
    },
  },
  {
    path: '/genome/phage-discovery',
    name: 'genome_phage_discovery',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '前噬菌体与噬菌体发现',
      titleKey: 'analysis.tool.phage_discovery.title',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      hubTool: 'phage_discovery',
      icon: 'analysis',
    },
  },
  {
    path: '/genome/phage-structure',
    name: 'genome_phage_structure',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '噬菌体结构与尾部形态预测',
      titleKey: 'analysis.tool.phage_structure.title',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      hubTool: 'phage_structure',
      icon: 'analysis',
    },
  },
  {
    path: '/genome/viewer',
    name: 'genome_viewer',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '基因组序列图谱可视化',
      titleKey: 'analysis.tool.viewer.title',
      stage: '基因组与注释',
      stageKey: 'nav.stage.genome',
      hubTool: 'viewer',
      icon: 'analysis',
    },
  },

  // 3. 比较与进化阶段
  {
    path: '/comparative/synteny',
    name: 'comparative_synteny',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '基因组共线性比较分析',
      titleKey: 'analysis.tool.synteny.title',
      stage: '比较与进化',
      stageKey: 'nav.stage.comparative',
      hubTool: 'synteny',
      icon: 'analysis',
    },
  },
  {
    path: '/comparative/pan-genomics',
    name: 'comparative_pan_genomics',
    component: () => import('../views/AnalysisView.vue'),
    meta: {
      title: '多样本泛基因组比较分析',
      titleKey: 'analysis.tool.pan_genomics.title',
      stage: '比较与进化',
      stageKey: 'nav.stage.comparative',
      hubTool: 'pan_genomics',
      icon: 'analysis',
    },
  },
  {
    path: '/comparative/phylo',
    name: 'comparative_phylo',
    component: () => import('../modules/phylo/components/PhyloWorkbench.vue'),
    meta: {
      title: '进化树分析与噬菌体分类',
      titleKey: 'phylo.wb.page_title',
      stage: '比较与进化',
      stageKey: 'nav.stage.comparative',
      icon: 'tree',
    },
  },

  // 4. 科研绘图工坊及其二级子路由
  {
    path: '/studio',
    name: 'studio',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '科研绘图工坊',
      titleKey: 'nav.tree',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      icon: 'tree',
    },
  },
  {
    path: '/studio/phylo-tree',
    name: 'studio_phylo_tree',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '系统发育树构建与多环出图',
      titleKey: 'studio.tool.phylo_tree.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'phylo_tree',
      icon: 'tree',
    },
  },
  {
    path: '/studio/viridic',
    name: 'studio_viridic',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: 'VIRIDIC 双向相似性与 ANI 矩阵',
      titleKey: 'studio.tool.viridic_heatmap.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'viridic_heatmap',
      icon: 'tree',
    },
  },
  {
    path: '/studio/genome-map',
    name: 'studio_genome_map',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '单株全基因组功能圈图与多轨图',
      titleKey: 'studio.tool.genome_map.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'genome_map',
      icon: 'tree',
    },
  },
  {
    path: '/studio/synteny',
    name: 'studio_synteny',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '比较基因组共线性丝带图',
      titleKey: 'studio.tool.synteny_ribbon.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'synteny_ribbon',
      icon: 'tree',
    },
  },
  {
    path: '/studio/diversity',
    name: 'studio_diversity',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '同种多株系核苷酸多样性 (Pi) 热点图',
      titleKey: 'studio.tool.diversity_window.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'diversity_window',
      icon: 'tree',
    },
  },
  {
    path: '/studio/gene-network',
    name: 'studio_gene_network',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '蛋白基因共享网络与构成华夫格图',
      titleKey: 'studio.tool.gene_network.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'gene_network',
      icon: 'tree',
    },
  },
  {
    path: '/studio/host-matrix',
    name: 'studio_host_matrix',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '双树联动宿主谱与特异性矩阵',
      titleKey: 'studio.tool.host_matrix.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'host_matrix',
      icon: 'tree',
    },
  },
  {
    path: '/studio/gene-abundance',
    name: 'studio_gene_abundance',
    component: () => import('../views/FigureStudioView.vue'),
    meta: {
      title: '基因类别丰度分面条形图',
      titleKey: 'studio.tool.gene_abundance.title',
      stage: '科研绘图工坊',
      stageKey: 'nav.stage.studio',
      hubTool: 'gene_abundance',
      icon: 'tree',
    },
  },

  // 5. 菌毒种管理
  {
    path: '/strain',
    name: 'strain',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '菌毒种库',
      titleKey: 'nav.strain',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      icon: 'strain',
    },
  },
  {
    path: '/strain/storage',
    name: 'strain_storage',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '冰箱与冻存盒位',
      titleKey: 'strain.tool.storage.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'storage',
      icon: 'strain',
    },
  },
  {
    path: '/strain/catalog',
    name: 'strain_catalog',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '菌株台账与入库',
      titleKey: 'strain.tool.catalog.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'catalog',
      catalogKind: 'bacteria',
      icon: 'strain',
    },
  },
  {
    path: '/strain/phage-catalog',
    name: 'strain_phage_catalog',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '噬菌体台账与入库',
      titleKey: 'strain.tool.phage_catalog.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'phage_catalog',
      catalogKind: 'phage',
      icon: 'strain',
    },
  },
  {
    path: '/strain/matching',
    name: 'strain_matching',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '菌株-噬菌体配型谱',
      titleKey: 'strain.tool.matching.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'matching',
      icon: 'strain',
    },
  },
  {
    path: '/strain/connectors',
    name: 'strain_connectors',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '在线文档与数据插件',
      titleKey: 'strain.tool.connectors.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'connectors',
      icon: 'strain',
    },
  },
  {
    path: '/strain/analytics',
    name: 'strain_analytics',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '在库统计',
      titleKey: 'strain.tool.analytics.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'analytics',
      icon: 'strain',
    },
  },
  {
    path: '/strain/taxonomy',
    name: 'strain_taxonomy',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '属码与保藏规则',
      titleKey: 'strain.tool.taxonomy.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'taxonomy',
      icon: 'strain',
    },
  },
  {
    path: '/strain/label-print',
    name: 'strain_label_print',
    component: () => import('../views/StrainView.vue'),
    meta: {
      title: '标签打印与模板工坊',
      titleKey: 'strain.tool.label_print.title',
      stage: '菌毒种管理',
      stageKey: 'nav.stage.strain',
      hubTool: 'label_print',
      icon: 'strain',
    },
  },

  // 6. 自动化流水线及二级子路由
  {
    path: '/automation',
    name: 'automation',
    component: () => import('../views/OtherToolsView.vue'),
    meta: {
      title: '自动化流水线',
      titleKey: 'nav.other_tools',
      stage: '自动化流水线',
      stageKey: 'nav.stage.automation',
      icon: 'other_tools',
    },
  },
  {
    path: '/automation/mail',
    name: 'automation_mail',
    component: () => import('../views/OtherToolsView.vue'),
    meta: {
      title: '邮件注释回传',
      titleKey: 'other.tab.mail_pipeline',
      stage: '自动化流水线',
      stageKey: 'nav.stage.automation',
      hubTool: 'mail_pipeline',
      icon: 'other_tools',
    },
  },
  {
    path: '/automation/sangon-16s',
    name: 'automation_sangon_16s',
    component: () => import('../views/OtherToolsView.vue'),
    meta: {
      title: '生工 16S 比对',
      titleKey: 'other.tab.sangon_16s',
      stage: '自动化流水线',
      stageKey: 'nav.stage.automation',
      hubTool: 'sangon_16s',
      icon: 'other_tools',
    },
  },
  {
    path: '/automation/detection-report',
    name: 'automation_detection_report',
    component: () => import('../views/OtherToolsView.vue'),
    meta: {
      title: '16S 检测报告',
      titleKey: 'other.tab.detection_report',
      stage: '自动化流水线',
      stageKey: 'nav.stage.automation',
      hubTool: 'detection_report',
      icon: 'other_tools',
    },
  },

  // 7. 系统与支持
  {
    path: '/settings',
    name: 'settings',
    component: () => import('../views/SettingsView.vue'),
    meta: {
      title: '设置',
      titleKey: 'nav.settings',
      stage: '系统与支持',
      stageKey: 'nav.stage.system',
      icon: 'settings',
    },
  },
  {
    path: '/help',
    name: 'help',
    component: () => import('../views/HelpView.vue'),
    meta: {
      title: '帮助',
      titleKey: 'nav.help',
      stage: '系统与支持',
      stageKey: 'nav.stage.system',
      icon: 'help',
    },
  },

  // 8. 历史路径无损重定向兼容
  {
    path: '/blast',
    redirect: '/sequence/blast',
  },
  {
    path: '/assembly',
    redirect: '/genome/assembly',
  },
  {
    path: '/tree',
    redirect: '/comparative/phylo',
  },
  {
    path: '/other-tools',
    redirect: '/automation',
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

export default router
