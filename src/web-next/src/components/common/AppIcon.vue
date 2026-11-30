<script lang="ts">
export const APP_ICON_NAMES = [
  'freezer',
  'sample',
  'phage',
  'bacteria',
  'virus',
  'dna',
  'storage-grid',
  'location',
  'auto-assign',
  'search',
  'filter',
  'edit',
  'eye',
  'trash',
  'unlink',
  'plus',
  'upload',
  'download',
  'history',
  'code-table',
  'verified',
  'recalibrate',
  'broom',
  'info',
  'chart-gauge',
  'tree',
  'hover-preview',
  'empty-search',
  'folder-import',
] as const

export type AppIconName = (typeof APP_ICON_NAMES)[number]

const ICON_SET: ReadonlySet<string> = new Set(APP_ICON_NAMES)

export function isAppIconName(val: string): val is AppIconName {
  return ICON_SET.has(val)
}

export function resolveSampleTypeIcon(sampleType?: string): AppIconName {
  const key = (sampleType || '').trim().toLowerCase()
  if (key.includes('phage') || key.includes('噬菌体')) return 'phage'
  if (key.includes('bacteria') || key.includes('microbe') || key.includes('菌')) return 'bacteria'
  if (key.includes('virus') || key.includes('病毒')) return 'virus'
  if (key.includes('genetic') || key.includes('plasmid') || key.includes('dna') || key.includes('质粒')) {
    return 'dna'
  }
  return 'sample'
}
</script>

<script setup lang="ts">
withDefaults(
  defineProps<{
    name: AppIconName
    size?: number | string
    strokeWidth?: number
  }>(),
  {
    size: 18,
    strokeWidth: 2,
  }
)
</script>

<template>
  <svg
    class="app-icon"
    viewBox="0 0 24 24"
    :width="size"
    :height="size"
    fill="none"
    stroke="currentColor"
    :stroke-width="strokeWidth"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <!-- 冰箱/超低温冷柜 -->
    <template v-if="name === 'freezer'">
      <rect x="5" y="2" width="14" height="20" rx="2" />
      <line x1="5" y1="10" x2="19" y2="10" />
      <line x1="8" y1="6" x2="8" y2="8" />
      <line x1="8" y1="13" x2="8" y2="16" />
      <line x1="7" y1="22" x2="7" y2="23" />
      <line x1="17" y1="22" x2="17" y2="23" />
    </template>

    <!-- 样本试管 -->
    <template v-else-if="name === 'sample'">
      <path d="M9 2h6" />
      <path d="M10 2v14a2 2 0 1 0 4 0V2" />
      <line x1="10" y1="11" x2="14" y2="11" />
    </template>

    <!-- 噬菌体（六边形衣壳 + 尾鞘 + 尾丝） -->
    <template v-else-if="name === 'phage'">
      <polygon points="12 2 17 5 17 10 12 13 7 10 7 5 12 2" />
      <line x1="12" y1="13" x2="12" y2="19" />
      <line x1="10" y1="16" x2="14" y2="16" />
      <polyline points="11 19 7 20 5 22" />
      <polyline points="13 19 17 20 19 22" />
    </template>

    <!-- 细菌/微生物菌体 -->
    <template v-else-if="name === 'bacteria'">
      <rect x="7" y="5" width="10" height="14" rx="5" />
      <path d="M9 10c1.5 1 4.5-1 6 0" />
      <path d="M9 14c1.5 1 4.5-1 6 0" />
      <path d="M4 9l3 1" />
      <path d="M4 15l3-1" />
      <path d="M17 10l3-1" />
      <path d="M17 14l3 1" />
    </template>

    <!-- 病毒棘突颗粒 -->
    <template v-else-if="name === 'virus'">
      <circle cx="12" cy="12" r="5" />
      <line x1="12" y1="3" x2="12" y2="7" />
      <line x1="12" y1="17" x2="12" y2="21" />
      <line x1="3" y1="12" x2="7" y2="12" />
      <line x1="17" y1="12" x2="21" y2="12" />
      <line x1="5.6" y1="5.6" x2="8.5" y2="8.5" />
      <line x1="15.5" y1="15.5" x2="18.4" y2="18.4" />
      <line x1="5.6" y1="18.4" x2="8.5" y2="15.5" />
      <line x1="15.5" y1="8.5" x2="18.4" y2="5.6" />
    </template>

    <!-- DNA 双螺旋 -->
    <template v-else-if="name === 'dna'">
      <path d="M6 3c0 5 12 4 12 9s-12 4-12 9" />
      <path d="M18 3c0 5-12 4-12 9s12 4 12 9" />
      <line x1="8" y1="6" x2="16" y2="6" />
      <line x1="8" y1="18" x2="16" y2="18" />
      <line x1="9" y1="12" x2="15" y2="12" />
    </template>

    <!-- 冻存盒矩阵孔位 -->
    <template v-else-if="name === 'storage-grid'">
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <line x1="9" y1="3" x2="9" y2="21" />
      <line x1="15" y1="3" x2="15" y2="21" />
      <line x1="3" y1="9" x2="21" y2="9" />
      <line x1="3" y1="15" x2="21" y2="15" />
    </template>

    <!-- 位置坐标图钉 -->
    <template v-else-if="name === 'location'">
      <path d="M21 10c0 6-9 12-9 12S3 16 3 10a9 9 0 0 1 18 0z" />
      <circle cx="12" cy="10" r="3" />
    </template>

    <!-- 自动分配（魔法轨迹 / 自动对齐网格） -->
    <template v-else-if="name === 'auto-assign'">
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="14" width="7" height="7" rx="1" />
      <path d="M14 6h5a2 2 0 0 1 2 2v3" />
      <polyline points="17 8 14 6 17 4" />
      <path d="M10 18H5a2 2 0 0 1-2-2v-3" />
    </template>

    <!-- 检索放大镜 -->
    <template v-else-if="name === 'search'">
      <circle cx="11" cy="11" r="7" />
      <line x1="21" y1="21" x2="16.2" y2="16.2" />
    </template>

    <!-- 漏斗筛选 -->
    <template v-else-if="name === 'filter'">
      <polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3" />
    </template>

    <!-- 编辑修改 -->
    <template v-else-if="name === 'edit'">
      <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
      <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
    </template>

    <!-- 查看详情 -->
    <template v-else-if="name === 'eye'">
      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
      <circle cx="12" cy="12" r="3" />
    </template>

    <!-- 删除回收 -->
    <template v-else-if="name === 'trash'">
      <polyline points="3 6 5 6 21 6" />
      <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
      <line x1="10" y1="11" x2="10" y2="17" />
      <line x1="14" y1="11" x2="14" y2="17" />
    </template>

    <!-- 解除绑定 -->
    <template v-else-if="name === 'unlink'">
      <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
      <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
      <line x1="4" y1="4" x2="20" y2="20" />
    </template>

    <!-- 新增/录入 -->
    <template v-else-if="name === 'plus'">
      <line x1="12" y1="5" x2="12" y2="19" />
      <line x1="5" y1="12" x2="19" y2="12" />
    </template>

    <!-- 上传文件 -->
    <template v-else-if="name === 'upload'">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="17 8 12 3 7 8" />
      <line x1="12" y1="3" x2="12" y2="15" />
    </template>

    <!-- 导出下载 -->
    <template v-else-if="name === 'download'">
      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
      <polyline points="7 10 12 15 17 10" />
      <line x1="12" y1="15" x2="12" y2="3" />
    </template>

    <!-- 历史记录 -->
    <template v-else-if="name === 'history'">
      <circle cx="12" cy="12" r="9" />
      <polyline points="12 7 12 12 15.5 14" />
    </template>

    <!-- 编码对照表 -->
    <template v-else-if="name === 'code-table'">
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <line x1="3" y1="10" x2="21" y2="10" />
      <line x1="9" y1="10" x2="9" y2="20" />
    </template>

    <!-- 官方认证对勾 -->
    <template v-else-if="name === 'verified'">
      <path d="M12 2l2.4 2.4 3.4-.3 1 3.3 2.9 1.8-.9 3.3.9 3.3-2.9 1.8-1 3.3-3.4-.3L12 22l-2.4-2.4-3.4.3-1-3.3-2.9-1.8.9-3.3-.9-3.3 2.9-1.8 1-3.3 3.4.3L12 2z" />
      <polyline points="9 12 11.2 14.2 15.5 9.8" />
    </template>

    <!-- 重校准同步 -->
    <template v-else-if="name === 'recalibrate'">
      <polyline points="23 4 23 10 17 10" />
      <polyline points="1 20 1 14 7 14" />
      <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15" />
    </template>

    <!-- 清理维护 -->
    <template v-else-if="name === 'broom'">
      <path d="M14 3l7 7-4 4-7-7 4-4z" />
      <path d="M10 7l-6 6c-1 1-1 3 0 4l3 3c1 1 3 1 4 0l6-6" />
      <line x1="5" y1="16" x2="8" y2="19" />
    </template>

    <!-- 提示信息 -->
    <template v-else-if="name === 'info'">
      <circle cx="12" cy="12" r="10" />
      <line x1="12" y1="16" x2="12" y2="12" />
      <line x1="12" y1="8" x2="12.01" y2="8" />
    </template>

    <!-- 使用率仪表盘 -->
    <template v-else-if="name === 'chart-gauge'">
      <path d="M12 14l4-4" />
      <path d="M3.34 19a10 10 0 1 1 17.32 0" />
      <circle cx="12" cy="14" r="1.5" />
    </template>

    <!-- 进化树 -->
    <template v-else-if="name === 'tree'">
      <path d="M4 5v14" />
      <path d="M4 8h6v-3h8" />
      <path d="M4 8h6v3h8" />
      <path d="M4 16h6v-2h8" />
      <path d="M4 16h6v3h8" />
    </template>

    <!-- 悬停预览占位 -->
    <template v-else-if="name === 'hover-preview'">
      <rect x="3" y="4" width="18" height="14" rx="2" />
      <circle cx="10" cy="10" r="2.2" />
      <path d="M14 14l3-2.5 2 1.5" />
      <path d="M8 21h8" />
    </template>

    <!-- 搜索无结果 -->
    <template v-else-if="name === 'empty-search'">
      <circle cx="11" cy="11" r="7" />
      <line x1="21" y1="21" x2="16.2" y2="16.2" />
      <line x1="8.5" y1="8.5" x2="13.5" y2="13.5" />
      <line x1="13.5" y1="8.5" x2="8.5" y2="13.5" />
    </template>

    <!-- 文件夹导入 -->
    <template v-else>
      <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
      <polyline points="12 11 12 17" />
      <polyline points="9 14 12 17 15 14" />
    </template>
  </svg>
</template>

<style scoped>
.app-icon {
  display: inline-block;
  flex-shrink: 0;
  vertical-align: middle;
}
</style>
