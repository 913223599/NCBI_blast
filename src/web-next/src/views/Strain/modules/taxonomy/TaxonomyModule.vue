<script setup lang="ts">
/**
 * TaxonomyModule - 编码词典与分类规范独立工作区
 * 承接 CodeLookupManager 并移除原弹窗模式的右侧悬浮关闭按钮留白限制。
 */
import CodeLookupManager from '../../../../components/strain/CodeLookupManager.vue'
</script>

<template>
  <div class="taxonomy-module">
    <div class="wb-card taxonomy-workspace-card">
      <CodeLookupManager />
    </div>
  </div>
</template>

<style scoped>
.taxonomy-module {
  height: 100%;
  min-height: 0;
  padding: 16px 20px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.taxonomy-workspace-card {
  flex: 1;
  min-height: 0;
  padding: 0;
  overflow: hidden;
}

.taxonomy-workspace-card :deep(.lookup-manager) {
  max-height: none;
  height: 100%;
}

.taxonomy-workspace-card :deep(.manager-header) {
  padding: 14px 20px;
}
</style>
