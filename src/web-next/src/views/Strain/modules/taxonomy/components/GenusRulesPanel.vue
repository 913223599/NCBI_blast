<script setup lang="ts">
/**
 * GenusRulesPanel - 实验室细菌与噬菌体属码、一株三管盒位与空缺编号实时规则看板
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { getBridge } from '../../../../../bridge'
import type { GenusRuleItem } from '../../../../../bridge/domains/biobankPreservation'
import { useAppStore } from '../../../../../stores/app'

type GenusCategoryTab = 'bacteria' | 'phage'

const PHAGE_CODE_PATTERN = /^[A-Z]{2}P[A-Z]$/

const appStore = useAppStore()
const rules = ref<GenusRuleItem[]>([])
const loading = ref(false)
const syncing = ref(false)
const saving = ref(false)
const activeCategory = ref<GenusCategoryTab>('bacteria')
const filterKeyword = ref('')

const form = reactive({
  genus_code: '',
  genus_cn: '',
  genus_latin: '',
  sheet_name: '',
  notes: '',
  sync_to_remote: true,
})

function isPhageCode(code: string): boolean {
  return PHAGE_CODE_PATTERN.test(code.trim().toUpperCase())
}

function isPhageRule(rule: GenusRuleItem): boolean {
  if (typeof rule.is_phage === 'boolean') return rule.is_phage
  if (typeof rule.category === 'string' && rule.category.trim()) {
    return rule.category.trim().toUpperCase() === 'P'
  }
  return isPhageCode(rule.genus_code)
}

const bacteriaRules = computed(() => rules.value.filter((rule) => !isPhageRule(rule)))
const phageRules = computed(() => rules.value.filter((rule) => isPhageRule(rule)))

const visibleRules = computed(() => {
  const source = activeCategory.value === 'phage' ? phageRules.value : bacteriaRules.value
  const kw = filterKeyword.value.trim().toLowerCase()
  if (!kw) return source
  return source.filter((rule) => {
    return (
      rule.genus_code.toLowerCase().includes(kw) ||
      rule.genus_cn.toLowerCase().includes(kw) ||
      (rule.genus_latin || '').toLowerCase().includes(kw) ||
      (rule.sheet_name || '').toLowerCase().includes(kw)
    )
  })
})

const isPhageTab = computed(() => activeCategory.value === 'phage')

async function loadRules(): Promise<void> {
  const bridge = getBridge()
  if (typeof bridge.listGenusRules !== 'function') return
  loading.value = true
  try {
    const res = await bridge.listGenusRules()
    if (Array.isArray(res?.rules)) {
      rules.value = res.rules
    }
  } finally {
    loading.value = false
  }
}

async function handleSuggestCode(): Promise<void> {
  const bridge = getBridge()
  if (typeof bridge.suggestGenusCode !== 'function') return
  if (!form.genus_cn.trim() && !form.genus_latin.trim()) {
    appStore.showNotification('请先输入中文属名与拉丁属名', 'warning')
    return
  }
  const category: 'B' | 'P' = isPhageTab.value ? 'P' : 'B'
  const res = await bridge.suggestGenusCode({
    genus_cn: form.genus_cn.trim(),
    genus_latin: form.genus_latin.trim(),
    category,
  })
  if (res?.suggested_code) {
    form.genus_code = res.suggested_code
    if (!form.sheet_name.trim()) form.sheet_name = res.suggested_code
    appStore.showNotification(`已按公式生成属码建议：${res.suggested_code} (${res.formula_note})`, 'info')
  }
}

async function handleSaveRule(): Promise<void> {
  const bridge = getBridge()
  if (typeof bridge.upsertGenusRule !== 'function') return
  if (!form.genus_code.trim() || !form.genus_cn.trim()) {
    appStore.showNotification('请填写属码与中文属名', 'warning')
    return
  }
  const code = form.genus_code.trim().toUpperCase()
  const savedIsPhage = isPhageCode(code)
  saving.value = true
  try {
    const res = await bridge.upsertGenusRule({
      genus_code: code,
      genus_cn: form.genus_cn.trim(),
      genus_latin: form.genus_latin.trim(),
      sheet_name: form.sheet_name.trim() || code,
      notes: form.notes.trim(),
      create_remote_sheet: form.sync_to_remote,
    })
    if (res?.error) {
      appStore.showNotification(`保存属码失败: ${res.error}`, 'error')
      return
    }
    const remoteSheetRes = res?.remote_sheet_result ?? res?.rule?.remote_sheet_result ?? null
    form.genus_code = ''
    form.genus_cn = ''
    form.genus_latin = ''
    form.sheet_name = ''
    form.notes = ''
    activeCategory.value = savedIsPhage ? 'phage' : 'bacteria'
    await loadRules()
    if (remoteSheetRes && !remoteSheetRes.ok) {
      appStore.showNotification(
        `已保存属码 ${code}，但远程建表未完成: ${remoteSheetRes.message}`,
        'warning'
      )
    } else if (remoteSheetRes?.created) {
      appStore.showNotification(
        savedIsPhage
          ? `已保存属码 ${code} 并在远程新建噬菌体属分表并登记编码汇总`
          : `已保存属码 ${code} 并在远程新建 20 列属分表并登记编码汇总`,
        'success'
      )
    } else if (remoteSheetRes?.already_exists) {
      appStore.showNotification(
        `已保存属码 ${code}（远程属分表已存在，已确认登记）`,
        'success'
      )
    } else {
      appStore.showNotification('已保存实验室属码规则', 'success')
    }
  } finally {
    saving.value = false
  }
}

async function handleSyncFromRemote(): Promise<void> {
  const bridge = getBridge()
  if (typeof bridge.syncGenusRulesFromRemote !== 'function') return
  syncing.value = true
  try {
    const res = await bridge.syncGenusRulesFromRemote()
    if (res?.error) {
      appStore.showNotification(`从编码汇总同步失败: ${res.error}`, 'error')
      return
    }
    if (Array.isArray(res?.rules)) {
      rules.value = res.rules
    } else {
      await loadRules()
    }
    appStore.showNotification(`已核对远端「编码汇总」，新增 ${res?.added_count ?? 0} 条属码`, 'success')
  } finally {
    syncing.value = false
  }
}

onMounted(() => {
  void loadRules()
})
</script>

<template>
  <div class="genus-rules-panel" data-testid="genus-rules-panel">
    <div class="rules-header">
      <div>
        <h3>实验室菌株与噬菌体属码规范</h3>
        <p v-if="!isPhageTab">
          4 位细菌属码公式：<code>[中文前2字首字母] + B + [拉丁首字母]</code>（杂菌固定 <code>ZJ</code>）·
          一株三管（<code>33 株 / 盒</code>）· 算号优先填补中间空缺流水号，无空缺再向后顺延。
        </p>
        <p v-else>
          4 位噬菌体属码公式：<code>[宿主中文前2字首字母] + P + [宿主拉丁首字母]</code> ·
          一株三管（<code>33 株 / 盒</code>）· 算号优先填补中间空缺流水号，无空缺再向后顺延。
        </p>
      </div>
      <div class="header-actions">
        <button
          type="button"
          class="wb-btn-outline"
          :disabled="syncing"
          data-testid="sync-genus-rules-btn"
          @click="handleSyncFromRemote"
        >
          {{ syncing ? '同步中...' : '从远端「编码汇总」同步' }}
        </button>
        <button type="button" class="wb-btn-outline" :disabled="loading" @click="loadRules">
          {{ loading ? '刷新中...' : '刷新统计' }}
        </button>
      </div>
    </div>

    <div class="category-bar">
      <div class="category-tabs" role="tablist" aria-label="属码类别切换">
        <button
          type="button"
          role="tab"
          class="category-tab"
          :class="{ active: activeCategory === 'bacteria' }"
          :aria-selected="activeCategory === 'bacteria'"
          data-testid="genus-tab-bacteria"
          @click="activeCategory = 'bacteria'"
        >
          <span>细菌属码 (B)</span>
          <span class="tab-badge">{{ bacteriaRules.length }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="category-tab"
          :class="{ active: activeCategory === 'phage' }"
          :aria-selected="activeCategory === 'phage'"
          data-testid="genus-tab-phage"
          @click="activeCategory = 'phage'"
        >
          <span>噬菌体属码 (P)</span>
          <span class="tab-badge">{{ phageRules.length }}</span>
        </button>
      </div>

      <div class="category-bar-right">
        <div class="flags-legend">
          <span>来源标识：</span>
          <span class="wb-chip"><code>-</code> 自采</span>
          <span class="wb-chip"><code>B</code> 购买/标准</span>
          <span class="wb-chip"><code>G</code> 赠送</span>
          <span class="wb-chip"><code>P</code> 产品分离</span>
          <span class="wb-chip"><code>T</code> 特殊/原管</span>
        </div>
        <input
          v-model="filterKeyword"
          type="text"
          class="wb-input filter-in"
          :placeholder="isPhageTab ? '筛选噬菌体属码/宿主属...' : '筛选细菌属码/属名...'"
          data-testid="genus-filter-input"
        />
      </div>
    </div>

    <div class="add-rule-row">
      <input
        v-model="form.genus_cn"
        class="wb-input"
        :placeholder="isPhageTab ? '宿主中文属名（如 摩根菌属）' : '中文属名（如 摩根菌属）'"
      />
      <input
        v-model="form.genus_latin"
        class="wb-input"
        :placeholder="isPhageTab ? '宿主拉丁属名（如 Morganella）' : '拉丁属名（如 Morganella）'"
      />
      <button type="button" class="wb-btn-outline" data-testid="suggest-genus-btn" @click="handleSuggestCode">
        {{ isPhageTab ? '推算噬菌体属码' : '公式推算' }}
      </button>
      <input
        v-model="form.genus_code"
        class="wb-input code-in"
        :placeholder="isPhageTab ? '4位噬菌体属码' : '4位细菌属码'"
        data-testid="rule-code-input"
      />
      <input v-model="form.sheet_name" class="wb-input code-in" placeholder="对应分表" />
      <button type="button" class="wb-btn-primary" :disabled="saving" data-testid="save-genus-rule-btn" @click="handleSaveRule">
        保存/登记属码
      </button>
      <label class="inline-check rule-sync-check">
        <input
          v-model="form.sync_to_remote"
          type="checkbox"
          data-testid="rule-sync-remote-checkbox"
        />
        <span>
          {{
            isPhageTab
              ? '同时在远程噬菌体入库表新建属分表并登记编码汇总'
              : '同时在远程细菌入库表新建 20 列属分表并登记编码汇总'
          }}
        </span>
      </label>
    </div>

    <div class="rules-table-wrap">
      <table class="rules-table">
        <thead>
          <tr>
            <th>属码</th>
            <th>{{ isPhageTab ? '宿主中文属名' : '中文名称' }}</th>
            <th>{{ isPhageTab ? '宿主拉丁属名' : '拉丁属名' }}</th>
            <th>分表</th>
            <th>在库 / 盒数</th>
            <th>中间空缺可补</th>
            <th>下一分配编号</th>
            <th>下一分配盒位</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in visibleRules" :key="r.genus_code">
            <td class="mono-bold">{{ r.genus_code }}</td>
            <td>{{ r.genus_cn }}</td>
            <td class="latin">{{ r.genus_latin || '-' }}</td>
            <td>{{ r.sheet_name }}</td>
            <td>{{ r.in_stock_count }} 株 / {{ r.box_count }} 盒</td>
            <td>
              <span v-if="r.gap_serials.length > 0" class="wb-chip info">
                缺 {{ r.gap_serials.join(', ') }}
              </span>
              <span v-else class="muted">无空缺</span>
            </td>
            <td class="mono">{{ r.next_sample_code }}</td>
            <td class="mono">{{ r.next_position }}</td>
          </tr>
          <tr v-if="visibleRules.length === 0">
            <td colspan="8" class="empty-row">
              {{ filterKeyword.trim() ? '未匹配到符合条件的属码规则' : (isPhageTab ? '暂无噬菌体属码规则' : '暂无细菌属码规则') }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.genus-rules-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.rules-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.rules-header h3 {
  margin: 0;
  font-size: 1rem;
  color: #0f172a;
}

.rules-header p {
  margin: 4px 0 0;
  font-size: 0.78rem;
  color: #64748b;
}

.header-actions {
  display: flex;
  gap: 8px;
}

.category-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.category-tabs {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px;
  background: #f1f5f9;
  border-radius: 8px;
}

.category-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, color 0.15s, box-shadow 0.15s;
}

.category-tab:hover {
  color: #0f172a;
}

.category-tab.active {
  background: #ffffff;
  color: #1d4ed8;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.tab-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #334155;
  font-size: 0.72rem;
  font-weight: 600;
}

.category-tab.active .tab-badge {
  background: #dbeafe;
  color: #1d4ed8;
}

.category-bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.flags-legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 0.76rem;
  color: #475569;
}

.filter-in {
  width: 200px;
  min-width: 160px;
}

.add-rule-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
}

.add-rule-row .wb-input {
  flex: 1;
  min-width: 140px;
}

.add-rule-row .code-in {
  max-width: 120px;
}

.inline-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  color: #334155;
  cursor: pointer;
}

.rule-sync-check {
  flex-basis: 100%;
}

.rules-table-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}

.rules-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.rules-table th,
.rules-table td {
  padding: 8px 12px;
  border-bottom: 1px solid #f1f5f9;
  text-align: left;
  white-space: nowrap;
}

.rules-table th {
  position: sticky;
  top: 0;
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}

.empty-row {
  text-align: center;
  color: #94a3b8;
  padding: 28px 12px;
}

.mono,
.mono-bold {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.mono-bold {
  font-weight: 700;
  color: #0f172a;
}

.latin {
  font-style: italic;
  color: #475569;
}

.muted {
  color: #94a3b8;
}
</style>
