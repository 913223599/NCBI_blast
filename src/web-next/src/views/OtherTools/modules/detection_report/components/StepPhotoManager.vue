<script setup lang="ts">
import { computed, ref } from 'vue'
import CopyAboveButton from '../../../../../components/common/CopyAboveButton.vue'
import { useConfirmDialog } from '../../../../../composables/useConfirmDialog'
import { photoUrl } from '../detectionReportApi'
import type { DetectionReportSnapshot, PhotoCropRect, ReportPhoto } from '../detectionReportTypes'
import PhotoCropDialog from './PhotoCropDialog.vue'

const props = defineProps<{
  snapshot: DetectionReportSnapshot
  photoKinds: Record<string, string>
  busy: boolean
}>()

const emit = defineEmits<{
  (e: 'upload', file: File, kind: string, caption: string, sampleIds: string[]): void
  (
    e: 'update',
    payload: {
      photo_id: string
      caption?: string
      kind?: string
      included?: boolean
      crop?: PhotoCropRect
      width_cm?: number
      height_cm?: number
    }
  ): void
  (e: 'remove', photoId: string): void
}>()

const { confirm } = useConfirmDialog()
const fileRef = ref<HTMLInputElement | null>(null)
const kind = ref('plate')
const caption = ref('')
const selectedGroupIds = ref<string[]>([])
const editingPhoto = ref<ReportPhoto | null>(null)

const totalBytes = computed(() =>
  (props.snapshot.project?.photos || []).reduce((acc, p) => acc + (p.size_bytes || 0), 0)
)
const totalMb = computed(() => (totalBytes.value / (1024 * 1024)).toFixed(2))
const groupList = computed(() => Object.values(props.snapshot.project?.groups || {}))

function photoSizeCm(photo: ReportPhoto): { w: number; h: number } {
  return {
    w: typeof photo.width_cm === 'number' ? photo.width_cm : 6.0,
    h: typeof photo.height_cm === 'number' ? photo.height_cm : 6.0,
  }
}

function photoRev(photo: ReportPhoto): string {
  const c = photo.crop
  const size = photoSizeCm(photo)
  return c ? `${c.x}-${c.y}-${c.w}-${c.h}-${size.w}-${size.h}` : `${size.w}-${size.h}`
}

function previewAspectStyle(photo: ReportPhoto): Record<string, string> {
  const size = photoSizeCm(photo)
  return { aspectRatio: `${size.w} / ${size.h}` }
}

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

function onSaveCrop(payload: { photo_id: string; crop: PhotoCropRect; width_cm: number; height_cm: number }): void {
  emit('update', payload)
  editingPhoto.value = null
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
  <section v-if="snapshot.project" class="dr-panel" aria-labelledby="dr-photo-heading">
    <div class="dr-section-head">
      <div>
        <h4 id="dr-photo-heading">样本附图管理</h4>
        <p class="dr-section-sub">
          默认居中裁切为 6.0 × 6.0 cm 方形并双栏并排显示，点击「裁切与尺寸」可拖动边框调整。图片独立落盘且不进入 AI 提示词。
        </p>
      </div>
      <span class="dr-chip info">
        {{ snapshot.project.photos.length }} / 60 张 · {{ totalMb }} / 16.00 MB
      </span>
    </div>

    <div class="dr-subpanel">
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
        <div class="dr-pill-group">
          <button
            v-for="g in groupList"
            :key="g.id"
            type="button"
            class="dr-pill-btn"
            :class="{ active: selectedGroupIds.includes(g.id) }"
            :aria-pressed="selectedGroupIds.includes(g.id)"
            @click="toggleGroup(g.id)"
          >
            {{ g.id }}
          </button>
        </div>
      </div>
    </div>

    <div
      class="dr-drop-zone"
      role="button"
      tabindex="0"
      @click="fileRef?.click()"
      @keydown.enter.prevent="fileRef?.click()"
      @keydown.space.prevent="fileRef?.click()"
    >
      <svg class="dr-drop-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <polyline points="21 15 16 10 5 21" />
      </svg>
      <p class="dr-drop-title">点击选择静态图片上传（可多选）</p>
      <p class="dr-drop-desc">支持 JPG / PNG / WebP，自动 EXIF 方向校正并压缩至 2000px 内</p>
      <input ref="fileRef" type="file" accept="image/jpeg,image/png,image/webp" multiple hidden @change="onFileChange" />
    </div>

    <div v-if="snapshot.project.photos.length === 0" class="dr-empty-hint">
      暂无附图，可直接点击下方「下一步」继续 AI 解读与审校。
    </div>
    <div v-else class="dr-photo-grid">
      <article v-for="(p, pIdx) in snapshot.project.photos" :key="p.id" class="dr-photo-card">
        <div class="dr-photo-thumb" :style="previewAspectStyle(p)">
          <img
            :src="photoUrl(snapshot.project.project_id, p.id, { rev: photoRev(p) })"
            :alt="p.caption || p.filename"
          />
        </div>
        <div class="dr-photo-body">
          <strong style="font-size: 12.5px; word-break: break-all">{{ p.filename }}</strong>
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap">
            <span style="font-size: 11.5px; color: #64748b">{{ photoKinds[p.kind] || p.kind }} · {{ p.width }} × {{ p.height }}</span>
            <span class="dr-chip info" data-testid="photo-size-badge">
              {{ photoSizeCm(p).w.toFixed(1) }} × {{ photoSizeCm(p).h.toFixed(1) }} cm · {{ photoSizeCm(p).w <= 7.8 ? '双栏' : '单栏' }}
            </span>
          </div>
          <div class="dr-inline-copy">
            <input
              type="text"
              class="dr-input compact"
              :value="p.caption"
              placeholder="编辑图注"
              @change="emit('update', { photo_id: p.id, caption: ($event.target as HTMLInputElement).value })"
            />
            <CopyAboveButton
              v-if="pIdx > 0"
              title="沿用上一张附图的图注"
              :disabled="!snapshot.project.photos[pIdx - 1]?.caption"
              @click="emit('update', { photo_id: p.id, caption: snapshot.project!.photos[pIdx - 1]!.caption })"
            />
          </div>
          <div class="dr-bar-between">
            <label class="dr-check-inline">
              <input
                type="checkbox"
                :checked="p.included"
                @change="emit('update', { photo_id: p.id, included: ($event.target as HTMLInputElement).checked })"
              />
              纳入报告
            </label>
            <div class="dr-bar-right" style="gap: 6px">
              <button
                type="button"
                class="dr-btn sm"
                :disabled="busy"
                data-testid="open-photo-crop-btn"
                @click="editingPhoto = p"
              >
                裁切与尺寸
              </button>
              <button type="button" class="dr-btn sm danger-outline" :disabled="busy" @click="confirmRemove(p.id, p.filename)">
                删除
              </button>
            </div>
          </div>
        </div>
      </article>
    </div>

    <PhotoCropDialog
      :project-id="snapshot.project.project_id"
      :photo="editingPhoto"
      :busy="busy"
      @save="onSaveCrop"
      @close="editingPhoto = null"
    />
  </section>
</template>
