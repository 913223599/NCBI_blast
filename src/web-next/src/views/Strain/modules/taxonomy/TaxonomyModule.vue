<script setup lang="ts">
/**
 * TaxonomyModule - 实验室属码与保藏规则独立工作区
 */
import GenusRulesPanel from './components/GenusRulesPanel.vue'
</script>

<template>
  <div class="taxonomy-module">
    <div class="wb-card taxonomy-workspace-card">
      <GenusRulesPanel data-testid="genus-rules-panel" />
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
  gap: 12px;
  overflow: hidden;
}

.taxonomy-workspace-card {
  flex: 1;
  min-height: 0;
  padding: 0;
  overflow: hidden;
}
</style>
