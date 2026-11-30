<script setup lang="ts">
/**
 * 兼容层：转发至公共生物组件 components/bio/ContigSelector.vue，避免历史导入断链
 */
import BioContigSelector, { type BioContigMetaItem } from '../../../../../components/bio/ContigSelector.vue'

defineProps<{
  contigs: BioContigMetaItem[]
  totalLength: number
  overallGc: number
}>()

const emit = defineEmits<{
  (e: 'update:selection', selectedIds: string[]): void
}>()
</script>

<template>
  <BioContigSelector
    :contigs="contigs"
    :total-length="totalLength"
    :overall-gc="overallGc"
    @update:selection="(ids) => emit('update:selection', ids)"
  />
</template>
