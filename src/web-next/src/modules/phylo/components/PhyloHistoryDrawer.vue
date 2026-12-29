<script setup lang="ts">
/**
 * PhyloHistoryDrawer - 系统发育历史任务抽屉（复用 BioDrawer）
 */
import { BioDrawer } from '../../../components/ui'
import HistoryPanel from './HistoryPanel.vue'

defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'opened-job'): void
}>()
</script>

<template>
  <BioDrawer
    :open="open"
    title="历史任务记录"
    size="sm"
    drawer-test-id="phylo-history-drawer"
    @close="emit('close')"
  >
    <HistoryPanel @opened-job="emit('opened-job')" />
  </BioDrawer>
</template>
