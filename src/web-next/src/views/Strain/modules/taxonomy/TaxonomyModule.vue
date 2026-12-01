<script setup lang="ts">
/**
 * TaxonomyModule - 编码词典与分类规范独立工作区
 * 默认展示「实验室属码与保藏规则（新）」，同时保留既有「14 位编码词典与分类翻译库」。
 */
import { ref } from 'vue'
import CodeLookupManager from '../../../../components/strain/CodeLookupManager.vue'
import GenusRulesPanel from './components/GenusRulesPanel.vue'

const activeTab = ref<'genus_rules' | 'legacy_dict'>('genus_rules')
</script>

<template>
  <div class="taxonomy-module">
    <div class="wb-card taxonomy-tabs-bar">
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'genus_rules' }"
        data-testid="taxonomy-tab-genus-rules"
        @click="activeTab = 'genus_rules'"
      >
        实验室属码与保藏规则
      </button>
      <button
        type="button"
        class="wb-tab-btn"
        :class="{ active: activeTab === 'legacy_dict' }"
        data-testid="taxonomy-tab-legacy-dict"
        @click="activeTab = 'legacy_dict'"
      >
        物种分类翻译与历史 14 位词典
      </button>
    </div>

    <div v-show="activeTab === 'genus_rules'" class="wb-card taxonomy-workspace-card">
      <GenusRulesPanel />
    </div>
    <div v-show="activeTab === 'legacy_dict'" class="wb-card taxonomy-workspace-card">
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
  gap: 12px;
  overflow: hidden;
}

.taxonomy-tabs-bar {
  flex-direction: row;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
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
