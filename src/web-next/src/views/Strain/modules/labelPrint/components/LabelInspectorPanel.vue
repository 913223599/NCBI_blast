<script setup lang="ts">
/**
 * LabelInspectorPanel - 图层对象树、数据变量池与属性检查器
 */
import { ref } from 'vue'
import type {
  LabelElement,
  LabelTemplateField,
} from '../../../../../bridge/domains/biobankLabelPrint'
import { shouldSubmitOnEnter } from '../../../../../utils/ime'

defineProps<{
  elements: LabelElement[]
  fields: LabelTemplateField[]
  selectedIndex: number | null
  selectedElement: LabelElement | null
}>()

const emit = defineEmits<{
  (e: 'select', index: number): void
  (e: 'update-element', index: number, field: keyof LabelElement, value: number | string | boolean): void
  (e: 'move-layer', index: number, delta: -1 | 1): void
  (e: 'toggle-lock', index: number): void
  (e: 'toggle-hidden', index: number): void
  (e: 'remove-element', index: number): void
  (e: 'add-field', key: string, label: string, defaultVal: string): void
  (e: 'remove-field', key: string): void
  (e: 'insert-macro', macro: string): void
}>()

const newFieldKey = ref('')
const newFieldLabel = ref('')
const newFieldDefault = ref('')

const TYPE_LABEL_MAP: Record<string, string> = {
  text: '文本',
  barcode: '条形码',
  qr: 'QR码',
  datamatrix: 'DM码',
  circle: '圆框',
  line: '直线',
  rect: '矩形',
}

function formatVarToken(key: string): string {
  return `{${key}}`
}

function submitNewField(): void {
  if (!newFieldKey.value.trim()) return
  emit('add-field', newFieldKey.value, newFieldLabel.value, newFieldDefault.value)
  newFieldKey.value = ''
  newFieldLabel.value = ''
  newFieldDefault.value = ''
}

function handleFieldEnter(ev: KeyboardEvent): void {
  if (!shouldSubmitOnEnter(ev)) return
  ev.preventDefault()
  submitNewField()
}
</script>

<template>
  <aside class="inspector-panel">
    <!-- 图层树 -->
    <section class="panel-card">
      <h4 class="card-title">图层对象 ({{ elements.length }})</h4>
      <div class="layer-list">
        <div
          v-for="(el, idx) in elements"
          :key="idx"
          class="layer-row"
          :class="{ active: selectedIndex === idx }"
          @click="emit('select', idx)"
        >
          <span class="layer-type">{{ TYPE_LABEL_MAP[el.type] || el.type }}</span>
          <span class="layer-name">{{ el.content || `${el.w || el.r || ''}×${el.h || ''}` }}</span>
          <div class="layer-btns" @click.stop>
            <button type="button" class="mini-btn" :disabled="idx === 0" @click="emit('move-layer', idx, -1)">上</button>
            <button type="button" class="mini-btn" :disabled="idx === elements.length - 1" @click="emit('move-layer', idx, 1)">下</button>
            <button type="button" class="mini-btn" @click="emit('toggle-lock', idx)">{{ el.locked ? '解' : '锁' }}</button>
            <button type="button" class="mini-btn" @click="emit('toggle-hidden', idx)">{{ el.hidden ? '显' : '隐' }}</button>
            <button type="button" class="mini-btn danger" @click="emit('remove-element', idx)">删</button>
          </div>
        </div>
      </div>
    </section>

    <!-- 变量池与宏 -->
    <section class="panel-card">
      <h4 class="card-title">数据变量池（点击注入选中元素）</h4>
      <div class="chip-wrap">
        <span v-for="f in fields" :key="f.key" class="var-chip">
          <button type="button" class="chip-insert" @click="emit('insert-macro', formatVarToken(f.key))">
            {{ f.label }} {{ formatVarToken(f.key) }}
          </button>
          <button type="button" class="chip-del" @click="emit('remove-field', f.key)">×</button>
        </span>
      </div>
      <div class="macro-row">
        <button type="button" class="wb-btn-outline mini-chip" @click="emit('insert-macro', '{date}')">+ 日期</button>
        <button type="button" class="wb-btn-outline mini-chip" @click="emit('insert-macro', '{date:+30d}')">+30天</button>
        <button type="button" class="wb-btn-outline mini-chip" @click="emit('insert-macro', '°C')">°C</button>
        <button type="button" class="wb-btn-outline mini-chip" @click="emit('insert-macro', 'µL')">µL</button>
      </div>
      <div class="add-var-row">
        <input
          v-model="newFieldKey"
          class="wb-input compact-in"
          placeholder="键名 (如 temp)"
          @keydown="handleFieldEnter"
        />
        <input
          v-model="newFieldLabel"
          class="wb-input compact-in"
          placeholder="中文名"
          @keydown="handleFieldEnter"
        />
        <button type="button" class="wb-btn-outline" @click="submitNewField">+ 变量</button>
      </div>
    </section>

    <!-- 属性检查器 -->
    <section class="panel-card">
      <h4 class="card-title">元素属性检查器</h4>
      <div v-if="!selectedElement || selectedIndex === null" class="empty-prop">
        请在画布或上方图层列表中选中一个元素进行编辑
      </div>
      <div v-else class="prop-grid">
        <div v-if="'content' in selectedElement || selectedElement.type === 'text' || selectedElement.type === 'barcode' || selectedElement.type === 'qr' || selectedElement.type === 'datamatrix'" class="prop-full">
          <label>内容 / 变量表达式</label>
          <input
            class="wb-input"
            :value="selectedElement.content || ''"
            @input="emit('update-element', selectedIndex, 'content', ($event.target as HTMLInputElement).value)"
          />
        </div>

        <div>
          <label>X 坐标 (dots)</label>
          <input
            type="number"
            class="wb-input"
            :value="selectedElement.x"
            @input="emit('update-element', selectedIndex, 'x', parseInt(($event.target as HTMLInputElement).value || '0', 10))"
          />
        </div>
        <div>
          <label>Y 坐标 (dots)</label>
          <input
            type="number"
            class="wb-input"
            :value="selectedElement.y"
            @input="emit('update-element', selectedIndex, 'y', parseInt(($event.target as HTMLInputElement).value || '0', 10))"
          />
        </div>

        <template v-if="selectedElement.type === 'text'">
          <div>
            <label>字号 (dots)</label>
            <input
              type="number"
              class="wb-input"
              :value="selectedElement.size ?? 14"
              @input="emit('update-element', selectedIndex, 'size', parseInt(($event.target as HTMLInputElement).value || '14', 10))"
            />
          </div>
          <div>
            <label>字体</label>
            <select
              class="wb-select"
              :value="selectedElement.font_family || 'msyh'"
              @change="emit('update-element', selectedIndex, 'font_family', ($event.target as HTMLSelectElement).value)"
            >
              <option value="msyh">微软雅黑</option>
              <option value="simhei">黑体</option>
              <option value="simsun">宋体</option>
              <option value="arial">Arial</option>
            </select>
          </div>
          <div>
            <label>对齐方式</label>
            <select
              class="wb-select"
              :value="selectedElement.align || 'left'"
              @change="emit('update-element', selectedIndex, 'align', ($event.target as HTMLSelectElement).value)"
            >
              <option value="left">左对齐</option>
              <option value="center">居中</option>
              <option value="right">右对齐</option>
            </select>
          </div>
          <div class="prop-checks">
            <label>
              <input
                type="checkbox"
                :checked="Boolean(selectedElement.bold)"
                @change="emit('update-element', selectedIndex, 'bold', ($event.target as HTMLInputElement).checked)"
              />
              <span>粗体</span>
            </label>
            <label>
              <input
                type="checkbox"
                :checked="Boolean(selectedElement.invert)"
                @change="emit('update-element', selectedIndex, 'invert', ($event.target as HTMLInputElement).checked)"
              />
              <span>反白黑底</span>
            </label>
          </div>
        </template>

        <template v-else-if="selectedElement.type === 'datamatrix'">
          <div class="prop-full">
            <label>DM 码边长 ({{ selectedElement.size ?? 40 }} dots)</label>
            <input
              type="range"
              min="20"
              max="100"
              :value="selectedElement.size ?? 40"
              @input="emit('update-element', selectedIndex, 'size', parseInt(($event.target as HTMLInputElement).value, 10))"
            />
          </div>
        </template>

        <template v-else-if="selectedElement.type === 'qr'">
          <div>
            <label>QR 放大倍数 (1-6)</label>
            <input
              type="number"
              min="1"
              max="6"
              class="wb-input"
              :value="selectedElement.mag ?? 3"
              @input="emit('update-element', selectedIndex, 'mag', parseInt(($event.target as HTMLInputElement).value || '3', 10))"
            />
          </div>
        </template>

        <template v-else-if="selectedElement.type === 'barcode'">
          <div>
            <label>宽度 (dots)</label>
            <input
              type="number"
              class="wb-input"
              :value="selectedElement.w ?? 180"
              @input="emit('update-element', selectedIndex, 'w', parseInt(($event.target as HTMLInputElement).value || '180', 10))"
            />
          </div>
          <div>
            <label>高度 (dots)</label>
            <input
              type="number"
              class="wb-input"
              :value="selectedElement.h ?? 42"
              @input="emit('update-element', selectedIndex, 'h', parseInt(($event.target as HTMLInputElement).value || '42', 10))"
            />
          </div>
        </template>

        <template v-else-if="selectedElement.type === 'rect'">
          <div>
            <label>宽 / 高</label>
            <div class="pair-in">
              <input
                type="number"
                class="wb-input"
                :value="selectedElement.w ?? 100"
                @input="emit('update-element', selectedIndex, 'w', parseInt(($event.target as HTMLInputElement).value || '100', 10))"
              />
              <input
                type="number"
                class="wb-input"
                :value="selectedElement.h ?? 60"
                @input="emit('update-element', selectedIndex, 'h', parseInt(($event.target as HTMLInputElement).value || '60', 10))"
              />
            </div>
          </div>
          <div>
            <label>线粗 / 圆角</label>
            <div class="pair-in">
              <input
                type="number"
                class="wb-input"
                :value="selectedElement.thickness ?? 1"
                @input="emit('update-element', selectedIndex, 'thickness', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
              />
              <input
                type="number"
                class="wb-input"
                :value="selectedElement.corner_radius ?? 0"
                @input="emit('update-element', selectedIndex, 'corner_radius', parseInt(($event.target as HTMLInputElement).value || '0', 10))"
              />
            </div>
          </div>
        </template>

        <template v-else-if="selectedElement.type === 'circle'">
          <div>
            <label>半径 (dots)</label>
            <input
              type="number"
              class="wb-input"
              :value="selectedElement.r ?? 36"
              @input="emit('update-element', selectedIndex, 'r', parseInt(($event.target as HTMLInputElement).value || '36', 10))"
            />
          </div>
          <div>
            <label>线粗 (dots)</label>
            <input
              type="number"
              class="wb-input"
              :value="selectedElement.thickness ?? 1"
              @input="emit('update-element', selectedIndex, 'thickness', parseInt(($event.target as HTMLInputElement).value || '1', 10))"
            />
          </div>
        </template>
      </div>
    </section>
  </aside>
</template>

<style scoped>
.inspector-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.panel-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.card-title {
  margin: 0;
  font-size: 0.82rem;
  font-weight: 700;
  color: #334155;
}
.layer-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 180px;
  overflow-y: auto;
}
.layer-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border-radius: 6px;
  border: 1px solid #f1f5f9;
  cursor: pointer;
  font-size: 0.75rem;
}
.layer-row:hover {
  background: #f8fafc;
}
.layer-row.active {
  background: #eff6ff;
  border-color: #93c5fd;
}
.layer-type {
  font-weight: 700;
  color: #2563eb;
  flex-shrink: 0;
}
.layer-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #475569;
}
.layer-btns {
  display: flex;
  gap: 2px;
}
.mini-btn {
  padding: 2px 5px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  border-radius: 4px;
  font-size: 0.68rem;
  cursor: pointer;
}
.mini-btn.danger {
  color: #dc2626;
  border-color: #fecaca;
}
.chip-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.var-chip {
  display: inline-flex;
  align-items: center;
  background: #f1f5f9;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  overflow: hidden;
}
.chip-insert {
  border: none;
  background: transparent;
  padding: 3px 6px;
  font-size: 0.72rem;
  cursor: pointer;
  color: #334155;
}
.chip-del {
  border: none;
  background: transparent;
  padding: 2px 5px;
  font-size: 0.72rem;
  color: #64748b;
  cursor: pointer;
}
.macro-row,
.add-var-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.mini-chip {
  padding: 2px 6px;
  font-size: 0.72rem;
}
.compact-in {
  flex: 1;
  min-width: 72px;
  padding: 4px 6px;
  font-size: 0.74rem;
}
.empty-prop {
  font-size: 0.78rem;
  color: #94a3b8;
  padding: 8px 0;
}
.prop-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  font-size: 0.75rem;
}
.prop-grid label {
  display: block;
  margin-bottom: 3px;
  font-weight: 600;
  color: #475569;
}
.prop-full {
  grid-column: 1 / -1;
}
.prop-checks {
  grid-column: 1 / -1;
  display: flex;
  gap: 12px;
  align-items: center;
}
.prop-checks label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin: 0;
}
.pair-in {
  display: flex;
  gap: 4px;
}
</style>
