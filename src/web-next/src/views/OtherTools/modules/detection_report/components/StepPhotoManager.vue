<script setup lang="ts">
import { computed, ref } from 'vue'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { photoUrl } from '../detectionReportApi'
import type { DetectionReportSnapshot } from '../detectionReportTypes'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  photoKinds: Record<string, string>
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'upload', file: File, kind: string, caption: string, sampleIds: string[]): void
  (e: 'update', payload: { photo_id: string; caption?: string; kind?: string; included?: boolean }): void
  (e: 'remove', photoId: string): void
}>()

const { confirm } = useConfirmDialog()
const fileRef = ref<HTMLInputElement | null>(null)
const kind = ref('plate')
const caption = ref('')
const selectedGroupIds = ref<string[]>([])

const totalBytes = computed(() =>
  (props.snapshot.project?.photos || []).reduce((acc, p) => acc + (p.size_bytes || 0), 0)
)
const totalMb = computed(() => (totalBytes.value / (1024 * 1024)).toFixed(2))
const groupList = computed(() => Object.values(props.snapshot.project?.groups || {}))

function onFileChange(ev: Event): void {
  const input = ev.target as HTMLInputElement
  const files = Array.from(input.files || [])
  for (const file of files) {
    emit('upload', file, kind.value, caption.value, [...selectedGroupIds.value])
  }
  caption.value = ''
  input.value = ''
}

function toggleGroup(gid: string): void {
  const idx = selectedGroupIds.value.indexOf(gid)
  if (idx >= 0) selectedGroupIds.value.splice(idx, 1)
  else selectedGroupIds.value.push(gid)
}

async function confirmRemove(photoId: string, filename: string): Promise<void> {
  const ok = await confirm({
    title: '删除样本附图',
    message: `确定移除附图「${filename}」？`,
    confirmText: '删除',
    cancelText: '取消',
    danger: true,
  })
  if (ok) emit('remove', photoId)
}
</script>

<template>
  <div v-if="snapshot.project" class="dr-panel">
    <div class="dr-bar-left" style="justify-content: space-between">
      <h4>样本附图管理（独立文件存储，不进入 AI 提示词）</h4>
      <span style="font-size: 12px; color: #475569">
        {{ snapshot.project.photos.length }} / 60 张 · {{ totalMb }} / 16.00 MB
      </span>
    </div>

    <div class="dr-grid-2">
      <div class="dr-field">
        <label for="dr-photo-kind">图片类型</label>
        <select id="dr-photo-kind" v-model="kind" class="dr-input">
          <option v-for="(label, k) in photoKinds" :key="k" :value="k">{{ label }}</option>
        </select>
      </div>
      <div class="dr-field">
        <label for="dr-photo-cap">图注（可选）</label>
        <input id="dr-photo-cap" v-model="caption" type="text" class="dr-input" placeholder="如：48h 平板分离菌落" />
      </div>
    </div>

    <div class="dr-field">
      <label>关联样本组（留空表示本批整体样本）</label>
      <div class="dr-bar-left">
        <button
          v-for="g in groupList"
          :key="g.id"
          type="button"
          class="dr-channel-tab"
          :class="{ active: selectedGroupIds.includes(g.id) }"
          @click="toggleGroup(g.id)"
        >
          {{ g.id }}
        </button>
      </div>
    </div>

    <div class="dr-drop-zone" @click="fileRef?.click()">
      点击选择 JPG / PNG / WebP 静态图片（自动 EXIF 校正并压缩至 2000px 内）
      <input ref="fileRef" type="file" accept="image/jpeg,image/png,image/webp" multiple hidden @change="onFileChange" />
    </div>

    <div v-if="snapshot.project.photos.length === 0" style="font-size: 12px; color: #64748b">
      暂无附图，可直接进入下一步。
    </div>
    <div v-else class="dr-photo-grid">
      <div v-for="p in snapshot.project.photos" :key="p.id" class="dr-photo-card">
        <img :src="photoUrl(snapshot.project.project_id, p.id)" :alt="p.caption || p.filename" />
        <div class="dr-photo-body">
          <strong style="font-size: 12px">{{ p.filename }}</strong>
          <span style="font-size: 11px; color: #64748b">{{ photoKinds[p.kind] || p.kind }} · {{ p.width }}x{{ p.height }}</span>
          <input
            type="text"
            class="dr-input"
            :value="p.caption"
            placeholder="编辑图注"
            @change="emit('update', { photo_id: p.id, caption: ($event.target as HTMLInputElement).value })"
          />
          <div class="dr-bar-left" style="justify-content: space-between">
            <label style="font-size: 11px; display: inline-flex; align-items: center; gap: 4px">
              <input
                type="checkbox"
                :checked="p.included"
                @change="emit('update', { photo_id: p.id, included: ($event.target as HTMLInputElement).checked })"
              />
              纳入报告
            </label>
            <button type="button" class="dr-btn danger" :disabled="busy" @click="confirmRemove(p.id, p.filename)">
              删除
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
