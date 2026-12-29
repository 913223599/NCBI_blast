<template>
  <BioDialog
    :open="true"
    size="xl"
    :show-close-button="false"
    :body-padding="false"
    @close="emit('close')"
  >
    <template #header>
      <div class="detail-header-inner">
        <div class="header-left">
          <div class="icon-wrapper">
            <AppIcon :name="resolveSampleTypeIcon(record.sampleType)" :size="22" />
          </div>
          <div>
            <h1 class="dialog-title">样本详情</h1>
            <p class="dialog-subtitle">{{ record.name }}</p>
          </div>
        </div>
        <div class="header-actions">
          <button v-if="!isEditing" type="button" class="wb-btn-outline" @click="toggleEditMode">编辑</button>
          <button v-if="!isEditing" type="button" class="wb-btn-outline" data-testid="detail-print-label-btn"
            @click="handlePrintLabel">
            打印标签
          </button>
          <button v-if="isEditing" type="button" class="btn-save" @click="handleSave">保存</button>
          <button type="button" class="wb-btn-outline danger" @click="handleDelete">删除</button>
          <button type="button" class="close-btn" aria-label="关闭" @click="emit('close')">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"
              stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
      </div>
    </template>

      <!-- 顶部发起分析动作区 -->
      <div v-if="!isEditing" class="dispatch-bar" data-testid="detail-dispatch-bar">
        <span class="dispatch-label">发起分析</span>
        <div class="dispatch-actions">
          <button type="button" class="dispatch-btn" data-testid="dispatch-annotation"
            :disabled="Boolean(dispatchingTarget)" @click="handleDispatchAnalysis('annotation')">
            功能注释
          </button>
          <button type="button" class="dispatch-btn" data-testid="dispatch-phage-discovery"
            :disabled="Boolean(dispatchingTarget)" @click="handleDispatchAnalysis('phage_discovery')">
            前噬菌体扫描
          </button>
          <button type="button" class="dispatch-btn" data-testid="dispatch-phage-structure"
            :disabled="Boolean(dispatchingTarget)" @click="handleDispatchAnalysis('phage_structure')">
            噬菌体结构预测
          </button>
          <button type="button" class="dispatch-btn" data-testid="dispatch-phylo" :disabled="Boolean(dispatchingTarget)"
            @click="handleDispatchAnalysis('phylo')">
            系统发育树
          </button>
        </div>
      </div>

      <!-- 详情资产 Tabs -->
      <div v-if="!isEditing" class="detail-tabs" data-testid="detail-asset-tabs">
        <button type="button" class="detail-tab-btn" :class="{ active: activeTab === 'overview' }"
          data-testid="tab-overview" @click="activeTab = 'overview'">
          基本档案
        </button>
        <button type="button" class="detail-tab-btn" :class="{ active: activeTab === 'assays' }"
          data-testid="tab-assays" @click="activeTab = 'assays'">
          裂解关联 / EOP ({{ lysisLinks.as_phage.length + lysisLinks.as_host.length }})
        </button>
        <button type="button" class="detail-tab-btn" :class="{ active: activeTab === 'batches' }"
          data-testid="tab-batches" @click="activeTab = 'batches'">
          传代批次与效价 ({{ sampleBatches.length }})
        </button>
        <button type="button" class="detail-tab-btn" :class="{ active: activeTab === 'links' }" data-testid="tab-links"
          @click="activeTab = 'links'">
          关联生信分析 ({{ analysisLinks.length }})
        </button>
      </div>

      <div class="wb-dialog-body">
        <div class="position-banner">
          <div class="position-icon">
            <AppIcon name="location" :size="18" />
          </div>
          <div class="position-details">
            <div class="position-path">{{ positionPath }}</div>
            <div class="position-label">位置：{{ record.position || '暂未分配盒位' }}</div>
          </div>
          <button v-if="record.freezerId && record.boxId" type="button" class="wb-btn-outline position-locate-btn"
            data-testid="detail-locate-3d-btn" @click="handleLocateIn3D">
            3D 定位
          </button>
        </div>

        <div v-if="!isEditing && activeTab === 'overview'" class="view-mode">
          <div class="info-section">
            <h4 class="section-label">基本信息</h4>
            <div class="info-grid">
              <div class="info-item">
                <span class="label">菌株编号</span>
                <span class="value mono" data-testid="detail-sample-code">{{ record.sampleCode || '-' }}</span>
              </div>
              <div class="info-item">
                <span class="label">原始编号</span>
                <span class="value mono" data-testid="detail-original-strain">{{ record.strain ||
                  String(record.metadata?.originalCode || '-') }}</span>
              </div>
              <div class="info-item">
                <span class="label">样本名称</span>
                <span class="value">{{ record.name }}</span>
              </div>
              <div class="info-item">
                <span class="label">NCBI 登录号</span>
                <span class="value mono">{{ record.accession || '-' }}</span>
              </div>
              <div class="info-item">
                <span class="label">物种名称</span>
                <span class="value">{{ record.species || '-' }}</span>
              </div>
              <div class="info-item">
                <span class="label">样本类型</span>
                <span class="value">
                  <span class="sample-type-badge">{{ getSampleTypeLabel(record.sampleType) }}</span>
                </span>
              </div>
              <div class="info-item">
                <span class="label">序列类型</span>
                <span class="value">
                  <span v-if="record.sequenceType" class="type-badge" :class="record.sequenceType.toLowerCase()">
                    {{ record.sequenceType }}
                  </span>
                  <span v-else>-</span>
                </span>
              </div>
            </div>
          </div>

          <div v-if="hasMetadata" class="info-section metadata-section">
            <h4 class="section-label">扩展属性</h4>
            <div class="info-grid">
              <div v-for="key in expectedMetadataKeys" :key="key" class="info-item"
                :class="{ 'full-width': isFullWidthMetadata(key, effectiveRecord.metadata?.[key]) }">
                <span class="label">{{ getMetadataLabel(key) }}</span>
                <div class="value">
                  <div v-if="Array.isArray(effectiveRecord.metadata?.[key]) && effectiveRecord.metadata[key].length > 0"
                    class="badge-group">
                    <span v-for="item in effectiveRecord.metadata[key]" :key="String(item)" class="meta-tag">{{ item
                      }}</span>
                  </div>
                  <span v-else-if="typeof effectiveRecord.metadata?.[key] === 'boolean'">
                    {{ effectiveRecord.metadata[key] ? '是' : '否' }}
                  </span>
                  <span v-else>{{ formatMetadataValue(key, effectiveRecord.metadata?.[key]) }}</span>
                </div>
              </div>
            </div>
          </div>

          <div class="info-section">
            <h4 class="section-label">采集与来源信息</h4>
            <div class="info-grid">
              <div class="info-item">
                <span class="label">采集地区</span>
                <span class="value">{{ record.country || '-' }}</span>
              </div>
              <div class="info-item">
                <span class="label">宿主</span>
                <span class="value">{{ record.host || String(record.metadata?.hostStrain || '-') }}</span>
              </div>
              <div class="info-item">
                <span class="label">入库时间</span>
                <span class="value">{{ formatDate(record.collectionDate || String(record.metadata?.storageDate || ''))
                  }}</span>
              </div>
              <div class="info-item full-width">
                <span class="label">分离来源</span>
                <span class="value">{{ record.source || '-' }}</span>
              </div>
            </div>
          </div>

          <div v-if="resolvedSequenceText" class="info-section">
            <h4 class="section-label">基础序列 (预览)</h4>
            <div class="wb-surface-muted">
              <pre class="sequence-text">{{ resolvedSequenceText }}</pre>
            </div>
          </div>

          <div class="info-section gene-db-section">
            <div class="section-header-flex">
              <h4 class="section-label">基因数据库关联 (Gene DB)</h4>
              <button v-if="!showAddGeneForm" type="button" class="btn-add-gene" @click="showAddGeneForm = true">
                + 关联新测序数据
              </button>
            </div>

            <div v-if="showAddGeneForm" class="inline-gene-form">
              <div class="form-grid-mini">
                <div class="mini-group">
                  <label>测序类型</label>
                  <select v-model="newGene.seqType" class="wb-select full-w">
                    <option value="16S">16S rRNA</option>
                    <option value="ITS">ITS</option>
                    <option value="WGS">全基因组 (WGS)</option>
                    <option value="Plasmid">质粒全长</option>
                    <option value="TargetGen">目标基因</option>
                  </select>
                </div>
                <div class="mini-group">
                  <label>测序标题/批次</label>
                  <input v-model="newGene.title" class="wb-input full-w" placeholder="如：20240409-16S-A1" />
                </div>
              </div>
              <div class="mini-group mt-2">
                <label>序列内容 (FASTA)</label>
                <textarea v-model="newGene.sequence" class="wb-textarea" rows="4" placeholder="粘贴序列..."></textarea>
              </div>
              <div class="mini-actions">
                <button type="button" class="wb-btn-outline" @click="showAddGeneForm = false">取消</button>
                <button type="button" class="btn-add-gene" :disabled="!newGene.sequence" @click="handleAddGene">
                  确认保存到基因库
                </button>
              </div>
            </div>

            <div class="gene-list">
              <div v-if="associatedSequences.length === 0 && !showAddGeneForm" class="gene-empty">
                暂未关联基因数据库记录
              </div>
              <div v-for="seq in associatedSequences" :key="seq.id" class="gene-item">
                <div class="gene-main">
                  <div class="gene-badge">{{ seq.seqType }}</div>
                  <div class="gene-title-row">
                    <span class="gene-name">{{ seq.title }}</span>
                    <span class="gene-len">{{ seq.seqLen }} bp</span>
                  </div>
                </div>
                <div class="gene-actions">
                  <button type="button" class="wb-btn-link" @click="copySeq(seq.sequence)">复制</button>
                  <button type="button" class="btn-gene-del" @click="handleDeleteGene(seq.id)">移除</button>
                </div>
              </div>
            </div>
          </div>

          <div class="info-section">
            <h4 class="section-label">系统信息</h4>
            <div class="info-grid">
              <div class="info-item">
                <span class="label">录入时间</span>
                <span class="value">{{ formatDateTime(record.addedAt) }}</span>
              </div>
              <div class="info-item">
                <span class="label">记录 ID</span>
                <span class="value mono">{{ record.id }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- Tab 2: 宿主裂解谱 / EOP -->
        <div v-else-if="!isEditing && activeTab === 'assays'" class="asset-tab-panel" data-testid="panel-assays">
          <div v-if="isLysisRelevant" class="lysis-link-panel">
            <div class="lysis-link-head">
              <h4 class="section-label">裂解关联（双向）</h4>
              <button type="button" class="btn-save" data-testid="lysis-link-open-btn" @click="openLysisLinkDialog">
                登记 / 编辑裂解关联
              </button>
            </div>
            <div class="lysis-summary">
              <span class="lysis-stat">
                本对象裂解 {{ positivePhageLinkCount }} · 被裂解 {{ positiveHostLinkCount }}
              </span>
              <span v-if="nonLyticLinkCount > 0" class="lysis-tip">
                另有 {{ nonLyticLinkCount }} 条无裂解测定（不计入裂解数）
              </span>
              <span class="lysis-tip">支持检索多选、已关联回显去重，并可编辑或解除关联</span>
            </div>
            <div v-if="lysisLinksLoading" class="gene-empty">正在加载裂解关联...</div>
            <div v-else-if="lysisLinks.as_phage.length === 0 && lysisLinks.as_host.length === 0" class="gene-empty"
              data-testid="lysis-link-empty">
              暂无裂解关联，点击右上角登记或解除
            </div>
            <template v-else>
              <div v-for="link in lysisLinks.as_phage" :key="`phage-${link.assay_id}`" class="lysis-link-row"
                data-testid="lysis-link-row-phage">
                <div class="lysis-link-info">
                  <span class="lysis-direction" :class="{ nonlytic: !isLyticAssay(link) }">
                    {{ isLyticAssay(link) ? '裂解' : '无裂解' }}
                  </span>
                  <span class="gene-name">{{ link.partner_name }}</span>
                  <span v-if="link.partner_sample_code" class="lysis-code">{{ link.partner_sample_code }}</span>
                  <span v-if="link.partner_species" class="lysis-species">{{ link.partner_species }}</span>
                  <span class="asset-chip grade" data-testid="lysis-link-grade-chip">
                    等级 {{ normalizeSpotGrade(link.spot_grade) || scoreToSpotGrade(link.lysis_score) }}
                  </span>
                  <span class="asset-chip score">Score: {{ link.lysis_score }}</span>
                  <span v-if="link.eop !== null && link.eop !== undefined" class="asset-chip">EOP: {{ link.eop }}</span>
                  <span v-if="link.notes" class="lysis-notes">{{ link.notes }}</span>
                </div>
                <button type="button" class="btn-gene-del" data-testid="lysis-link-unlink-btn"
                  @click="handleDeleteLysisLink(link.assay_id, link.partner_name)">
                  解除
                </button>
              </div>
              <div v-for="link in lysisLinks.as_host" :key="`host-${link.assay_id}`" class="lysis-link-row"
                data-testid="lysis-link-row-host">
                <div class="lysis-link-info">
                  <span class="lysis-direction host" :class="{ nonlytic: !isLyticAssay(link) }">
                    {{ isLyticAssay(link) ? '被裂解' : '不被裂解' }}
                  </span>
                  <span class="gene-name">{{ link.partner_name }}</span>
                  <span v-if="link.partner_sample_code" class="lysis-code">{{ link.partner_sample_code }}</span>
                  <span v-if="link.partner_species" class="lysis-species">{{ link.partner_species }}</span>
                  <span class="asset-chip grade" data-testid="lysis-link-grade-chip">
                    等级 {{ normalizeSpotGrade(link.spot_grade) || scoreToSpotGrade(link.lysis_score) }}
                  </span>
                  <span class="asset-chip score">Score: {{ link.lysis_score }}</span>
                  <span v-if="link.eop !== null && link.eop !== undefined" class="asset-chip">EOP: {{ link.eop }}</span>
                  <span v-if="link.notes" class="lysis-notes">{{ link.notes }}</span>
                </div>
                <button type="button" class="btn-gene-del" data-testid="lysis-link-unlink-btn"
                  @click="handleDeleteLysisLink(link.assay_id, link.partner_name)">
                  解除
                </button>
              </div>
            </template>
          </div>

          <div v-if="isPhageRecord" class="inline-asset-form">
            <h4 class="section-label">录入宿主裂解谱测定</h4>
            <div class="asset-form-grid">
              <div class="mini-group">
                <label>宿主名称 *</label>
                <input v-model="newAssay.host_name" data-testid="assay-host-input" class="wb-input full-w"
                  placeholder="如：E. coli MG1655" />
              </div>
              <div class="mini-group">
                <label>宿主物种</label>
                <input v-model="newAssay.host_species" data-testid="assay-species-input" class="wb-input full-w"
                  placeholder="如：Escherichia coli" />
              </div>
              <div class="mini-group">
                <label>测定法</label>
                <select v-model="newAssay.assay_type" data-testid="assay-type-select" class="wb-select full-w">
                  <option value="spot">点斑法 (spot)</option>
                  <option value="eop">成斑率 (eop)</option>
                  <option value="liquid">液体裂解 (liquid)</option>
                </select>
              </div>
              <div class="mini-group">
                <label>裂解等级 / 评分 (0-5)</label>
                <select v-model="newAssay.spot_grade" data-testid="assay-score-select" class="wb-select full-w">
                  <option v-for="opt in SPOT_GRADE_OPTIONS" :key="opt.value" :value="opt.value">
                    {{ opt.label }}
                  </option>
                </select>
              </div>
              <div class="mini-group">
                <label>EOP 效价比</label>
                <input v-model="newAssay.eop" data-testid="assay-eop-input" class="wb-input full-w"
                  placeholder="如：0.85" />
              </div>
              <div class="mini-group">
                <label>噬斑直径 (mm)</label>
                <input v-model="newAssay.plaque_diameter_mm" data-testid="assay-plaque-input" class="wb-input full-w"
                  placeholder="如：2.4" />
              </div>
              <div class="mini-group">
                <label>晕环直径 (mm)</label>
                <input v-model="newAssay.halo_diameter_mm" data-testid="assay-halo-input" class="wb-input full-w"
                  placeholder="如：4.5" />
              </div>
              <div class="mini-group">
                <label>备注</label>
                <input v-model="newAssay.notes" class="wb-input full-w" placeholder="可选备注" />
              </div>
            </div>
            <div class="mini-actions">
              <button type="button" class="btn-save" data-testid="assay-submit-btn"
                :disabled="!newAssay.host_name.trim()" @click="handleSaveAssay">
                保存测定记录
              </button>
            </div>
          </div>
          <div v-else-if="!isLysisRelevant" class="gene-empty">当前样本类型不支持噬菌体 ⇄ 菌株裂解关联登记</div>
        </div>

        <!-- Tab 3: 传代批次与效价 -->
        <div v-else-if="!isEditing && activeTab === 'batches'" class="asset-tab-panel" data-testid="panel-batches">
          <div class="inline-asset-form">
            <h4 class="section-label">登记传代批次与效价</h4>
            <div class="asset-form-grid">
              <div class="mini-group">
                <label>批次编号 *</label>
                <input v-model="newBatch.batch_code" data-testid="batch-code-input" class="wb-input full-w"
                  placeholder="如：B2026-P3" />
              </div>
              <div class="mini-group">
                <label>传代代次</label>
                <input v-model.number="newBatch.passage_number" data-testid="batch-passage-input" type="number" min="0"
                  class="wb-input full-w" />
              </div>
              <div class="mini-group">
                <label>初始效价</label>
                <input v-model="newBatch.initial_titer" data-testid="batch-initial-titer-input" class="wb-input full-w"
                  placeholder="如：1e10" />
              </div>
              <div class="mini-group">
                <label>当前效价</label>
                <input v-model="newBatch.current_titer" data-testid="batch-current-titer-input" class="wb-input full-w"
                  placeholder="如：8e9" />
              </div>
              <div class="mini-group">
                <label>效价单位</label>
                <input v-model="newBatch.titer_unit" class="wb-input full-w" placeholder="PFU/mL" />
              </div>
              <div class="mini-group">
                <label>保存温度</label>
                <input v-model="newBatch.storage_temp" data-testid="batch-temp-input" class="wb-input full-w"
                  placeholder="如：-80°C / 4°C" />
              </div>
            </div>
            <div class="mini-actions">
              <button type="button" class="btn-save" data-testid="batch-submit-btn"
                :disabled="!newBatch.batch_code.trim()" @click="handleSaveBatch">
                保存传代批次
              </button>
            </div>
          </div>

          <div class="asset-list">
            <div v-if="batchesLoading" class="gene-empty">正在加载传代批次记录...</div>
            <div v-else-if="sampleBatches.length === 0" class="gene-empty">暂无传代批次记录</div>
            <div v-for="batch in sampleBatches" :key="batch.id" class="asset-item" data-testid="batch-row">
              <div class="asset-item-main">
                <div class="asset-item-title">
                  <span class="gene-name mono">{{ batch.batch_code }}</span>
                  <span class="asset-chip">P{{ batch.passage_number }}</span>
                  <span v-if="batch.storage_temp" class="asset-chip">{{ batch.storage_temp }}</span>
                </div>
                <div class="asset-item-sub">
                  <span v-if="batch.initial_titer !== null && batch.initial_titer !== undefined">
                    初始: {{ formatTiterScientific(batch.initial_titer) }} {{ batch.titer_unit }}
                  </span>
                  <span v-if="batch.current_titer !== null && batch.current_titer !== undefined">
                    当前: {{ formatTiterScientific(batch.current_titer) }} {{ batch.titer_unit }}
                  </span>
                  <span v-if="batch.notes">{{ batch.notes }}</span>
                </div>
              </div>
              <button type="button" class="btn-gene-del" data-testid="batch-delete-btn"
                @click="handleDeleteBatch(batch.id)">
                删除
              </button>
            </div>
          </div>
        </div>

        <!-- Tab 4: 关联生信分析 -->
        <div v-else-if="!isEditing && activeTab === 'links'" class="asset-tab-panel" data-testid="panel-links">
          <div class="link-bind-bar" data-testid="detail-bind-existing-task-bar">
            <div class="link-bind-select">
              <SearchableSampleSelect
                v-model="selectedLinkTaskKey"
                :options="linkableTaskOptions"
                :loading="linkableTasksLoading"
                :show-import-option="false"
                :show-category-tabs="false"
                placeholder="关联已完成的注释 / 结构 / 前噬菌体 / 组装任务..."
                search-placeholder="搜索任务名或模块..."
                count-unit="个可关联任务"
              />
            </div>
            <button
              type="button"
              class="btn-save bind-task-btn"
              :disabled="!selectedLinkTaskKey || bindingExistingTask"
              data-testid="detail-bind-task-btn"
              @click="handleBindExistingTask"
            >
              {{ bindingExistingTask ? '关联中...' : '关联已有任务' }}
            </button>
          </div>

          <div class="asset-list">
            <div v-if="linksLoading" class="gene-empty">正在加载关联生信分析记录...</div>
            <div v-else-if="analysisLinks.length === 0" class="gene-empty">
              暂无关联生信分析任务，可在上方直接关联已有任务，或通过顶部「发起分析」创建。
            </div>
            <div v-for="link in analysisLinks" :key="link.id" class="asset-item" data-testid="link-row">
              <div class="asset-item-main">
                <div class="asset-item-title">
                  <span class="gene-name">{{ link.task_name || link.task_id }}</span>
                  <span class="asset-chip">{{ formatAnalysisModuleLabel(link.module) }}</span>
                  <span class="asset-chip status">{{ link.status }}</span>
                </div>
                <div class="asset-item-sub">
                  <span>摘要: {{ formatLinkSummary(link) }}</span>
                </div>
              </div>
              <div class="gene-actions">
                <button
                  v-if="isPhageRecord && (link.module === 'annotation' || link.module === 'phage_structure')"
                  type="button"
                  class="wb-btn-link"
                  data-testid="link-predict-host-btn"
                  @click="openPredictHostRangeFromLink(link)"
                >
                  预测宿主谱
                </button>
                <button type="button" class="wb-btn-link" data-testid="link-open-btn"
                  @click="openAnalysisLinkResult(link)">
                  查看结果
                </button>
                <button type="button" class="btn-gene-del" data-testid="link-delete-btn"
                  @click="handleDeleteLink(link.id)">
                  移除
                </button>
              </div>
            </div>
          </div>
        </div>

        <div v-else class="edit-mode">
          <div class="form-section">
            <h4 class="section-label">基本信息</h4>
            <div class="form-row">
              <div class="form-group">
                <label>样本名称 <span class="required">*</span></label>
                <input v-model="editForm.name" class="wb-input full-w" placeholder="例如：E. coli K-12" />
              </div>
              <div class="form-group">
                <label>原始编号</label>
                <input v-model="editForm.strain" data-testid="detail-edit-strain-input" class="wb-input full-w"
                  placeholder="例如：ATCC 25922 / 原保菌管号" />
              </div>
            </div>

            <div class="form-row">
              <div class="form-group">
                <label>NCBI 登录号</label>
                <input v-model="editForm.accession" class="wb-input full-w" placeholder="例如：NC_000913" />
              </div>
              <div class="form-group">
                <label>物种名称</label>
                <input v-model="editForm.species" class="wb-input full-w" placeholder="例如：Escherichia coli" />
              </div>
            </div>

            <div class="form-row">
              <div class="form-group">
                <label>样本类型</label>
                <div class="select-box-neo" @click.stop="toggleDropdown('sampleType')">
                  {{ getSampleTypeLabel(editForm.sampleType) }} <span class="arrow">▼</span>
                  <div v-if="openDropdown === 'sampleType'" class="dropdown-list">
                    <div v-for="option in SAMPLE_TYPE_OPTIONS" :key="option.value" class="opt"
                      :class="{ selected: editForm.sampleType === option.value }"
                      @click.stop="selectOption('sampleType', option.value)">
                      {{ option.label }}
                    </div>
                  </div>
                </div>
              </div>
              <div class="form-group">
                <label>序列类型</label>
                <div class="select-box-neo" @click.stop="toggleDropdown('sequenceType')">
                  {{ getSequenceTypeLabel() }} <span class="arrow">▼</span>
                  <div v-if="openDropdown === 'sequenceType'" class="dropdown-list">
                    <div v-for="option in SEQUENCE_TYPE_OPTIONS" :key="option.value" class="opt"
                      :class="{ selected: editForm.sequenceType === option.value }"
                      @click.stop="selectOption('sequenceType', option.value)">
                      {{ option.label }}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div class="form-section">
            <div class="section-header-flex">
              <h4 class="section-label">扩展属性</h4>
              <span class="type-tag">{{ getSampleTypeLabel(editForm.sampleType) }} 特有字段</span>
            </div>
            <div class="wb-surface-muted metadata-container">
              <BaseMetadataForm v-model="editForm.metadata" />
              <div class="divider"></div>
              <div class="dynamic-metadata-area">
                <MicrobeForm v-if="['Bacteria', 'Fungi', 'Archaea'].includes(editForm.sampleType)"
                  v-model="editForm.metadata" />
                <PhageForm v-if="editForm.sampleType === 'Phage'" v-model="editForm.metadata" />
                <GeneticForm v-if="['Plasmid', 'GenomicDNA', 'RNA', 'Oligo', 'Library'].includes(editForm.sampleType)"
                  v-model="editForm.metadata" />
                <VirusForm v-if="editForm.sampleType === 'Virus'" v-model="editForm.metadata" />
                <ProteinForm
                  v-if="['Protein', 'Enzyme', 'Antibody', 'Peptide', 'Antigen'].includes(editForm.sampleType)"
                  v-model="editForm.metadata" />
                <CellForm v-if="['CellLine', 'CompetentCell', 'Hybridomas'].includes(editForm.sampleType)"
                  v-model="editForm.metadata" />
              </div>
            </div>
          </div>

          <div class="form-section">
            <h4 class="section-label">采集与来源信息</h4>
            <div class="form-row">
              <div v-if="editForm.sampleType !== 'Phage'" class="form-group">
                <label>宿主</label>
                <input v-model="editForm.host" data-testid="detail-common-host-input" class="wb-input full-w"
                  placeholder="例如：凡纳滨对虾 / Human" />
              </div>
              <div class="form-group">
                <label>采集地区</label>
                <input v-model="editForm.country" class="wb-input full-w" placeholder="例如：山东青岛" />
              </div>
            </div>
            <div class="form-row">
              <div class="form-group">
                <label>入库时间</label>
                <input v-model="editForm.collectionDate" class="wb-input full-w" type="date" />
              </div>
              <div class="form-group">
                <label>分离来源</label>
                <input v-model="editForm.source" class="wb-input full-w" placeholder="例如：对虾肝胰腺 / 临床分离株" />
              </div>
            </div>
            <div class="form-group">
              <label>序列数据</label>
              <textarea v-model="editForm.sequence" class="wb-textarea" placeholder=">Sequence_Title&#10;ATGCGATCG..."
                rows="6"></textarea>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <button type="button" class="wb-btn-outline footer-btn" @click="emit('close')">关闭</button>
        <button v-if="isEditing" type="button" class="btn-save footer-btn" @click="handleSave">保存更改</button>
      </template>
  </BioDialog>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { BioDialog } from '../ui'
import { useStrainStore, type StrainRecord } from '../../stores/strain'
import { parseTubeSlotLabels } from '../../stores/strain/freezerNaming'
import { formatTiterScientific } from '../../utils/titerFormat'
import { isBacteriaType, isPhageType, pickDefaultLabelTemplateId } from '../../stores/strain/sampleTypeUtils'
import { SPOT_GRADE_OPTIONS, isLyticAssay, normalizeSpotGrade, scoreToSpotGrade } from '../../utils/lysisGrading'
import { strainRecordsToLabelRecords } from '../../views/Strain/modules/labelPrint/engine/recordMapper'
import AppIcon, { resolveSampleTypeIcon } from '../common/AppIcon.vue'
import SearchableSampleSelect from '../common/SearchableSampleSelect.vue'
import BaseMetadataForm from './forms/BaseMetadataForm.vue'
import MicrobeForm from './forms/MicrobeForm.vue'
import GeneticForm from './forms/GeneticForm.vue'
import VirusForm from './forms/VirusForm.vue'
import ProteinForm from './forms/ProteinForm.vue'
import CellForm from './forms/CellForm.vue'
import PhageForm from './forms/PhageForm.vue'
import {
  SAMPLE_TYPE_OPTIONS,
  SEQUENCE_TYPE_OPTIONS,
  useSampleDetail,
} from './detail/useSampleDetail'

const props = defineProps<{
  record: StrainRecord
}>()

const isPhageRecord = computed(() => isPhageType(props.record.sampleType))
const isLysisRelevant = computed(
  () => isPhageType(props.record.sampleType) || isBacteriaType(props.record.sampleType),
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'deleted'): void
}>()

const strainStore = useStrainStore()
let router: ReturnType<typeof useRouter> | undefined
try {
  router = useRouter()
} catch {
  router = undefined
}

const {
  activeTab,
  isEditing,
  openDropdown,
  associatedSequences,
  effectiveRecord,
  resolvedSequenceText,
  dispatchingTarget,
  lysisLinks,
  lysisLinksLoading,
  openLysisLinkDialog,
  newAssay,
  sampleBatches,
  batchesLoading,
  newBatch,
  analysisLinks,
  linksLoading,
  linkableTaskOptions,
  linkableTasksLoading,
  selectedLinkTaskKey,
  bindingExistingTask,
  showAddGeneForm,
  newGene,
  editForm,
  expectedMetadataKeys,
  hasMetadata,
  positionPath,
  formatMetadataValue,
  toggleEditMode,
  handleSave,
  handleDelete,
  formatDate,
  formatDateTime,
  getSequenceTypeLabel,
  getSampleTypeLabel,
  toggleDropdown,
  getMetadataLabel,
  isFullWidthMetadata,
  selectOption,
  handleAddGene,
  handleDeleteGene,
  copySeq,
  handleSaveAssay,
  handleDeleteLysisLink,
  handleSaveBatch,
  handleDeleteBatch,
  handleBindExistingTask,
  handleDeleteLink,
  handleDispatchAnalysis,
  openAnalysisLinkResult,
  openPredictHostRangeFromLink,
  formatLinkSummary,
  formatAnalysisModuleLabel,
} = useSampleDetail(props, emit)

function handlePrintLabel(): void {
  const cur = effectiveRecord.value
  const labelRecords = strainRecordsToLabelRecords([cur], true)
  strainStore.openLabelPrintModal({
    title: `样本 ${cur.sampleCode || cur.name}`,
    rawStrainRecords: [cur],
    records: labelRecords,
    suggestedTemplateId: pickDefaultLabelTemplateId(labelRecords),
    expandTubes: true,
  })
}

function handleLocateIn3D(): void {
  const cur = effectiveRecord.value
  if (!cur.freezerId || !cur.boxId) return
  strainStore.requestLocateIn3D({
    mode: 'single',
    target: {
      freezerId: cur.freezerId,
      shelfId: cur.shelfId,
      cabinetId: cur.cabinetId,
      drawerId: cur.drawerId,
      boxId: cur.boxId,
      position: cur.position,
      positions: parseTubeSlotLabels(cur.position, cur.metadata),
      sampleCode: cur.sampleCode,
      species: cur.species,
    },
  })
  emit('close')
  if (router && typeof router.push === 'function') {
    void router.push('/strain/storage')
  }
}

const positivePhageLinkCount = computed(
  () => lysisLinks.value.as_phage.filter((item) => isLyticAssay(item)).length,
)
const positiveHostLinkCount = computed(
  () => lysisLinks.value.as_host.filter((item) => isLyticAssay(item)).length,
)
const nonLyticLinkCount = computed(() => {
  const total = lysisLinks.value.as_phage.length + lysisLinks.value.as_host.length
  return Math.max(0, total - positivePhageLinkCount.value - positiveHostLinkCount.value)
})
</script>

<style scoped>
.detail-header-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
}
.detail-dialog {
  width: 720px;
}

.header-left,
.header-actions,
.gene-main,
.gene-actions,
.mini-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.icon-wrapper {
  width: 40px;
  height: 40px;
  background: linear-gradient(135deg, #f0fdf4, #dcfce7);
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #16a34a;
  flex-shrink: 0;
}

.dialog-title {
  font-size: 1.1rem;
  font-weight: 800;
  color: #0f172a;
  margin: 0 0 2px;
}

.dialog-subtitle {
  font-size: 0.75rem;
  color: #64748b;
  margin: 0;
}

.btn-save {
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 0.8rem;
  font-weight: 600;
  border: none;
  color: #ffffff;
  background: #10b981;
  cursor: pointer;
}

.btn-save:hover:not(:disabled) {
  background: #059669;
}

.btn-save:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.footer-btn {
  padding: 9px 22px;
  font-size: 0.9rem;
}

.close-btn {
  background: none;
  border: none;
  color: #94a3b8;
  cursor: pointer;
  padding: 6px 8px;
  border-radius: 6px;
}

.close-btn:hover {
  background: #f1f5f9;
  color: #1e293b;
}

.dispatch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 24px;
  background: #f8fafc;
  border-bottom: 1px solid #e2e8f0;
  flex-wrap: wrap;
}

.dispatch-label {
  font-size: 0.78rem;
  font-weight: 700;
  color: #334155;
}

.dispatch-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.dispatch-btn {
  padding: 5px 11px;
  border-radius: 6px;
  border: 1px solid #bfdbfe;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 0.76rem;
  font-weight: 600;
  cursor: pointer;
}

.dispatch-btn:hover:not(:disabled) {
  background: #dbeafe;
  border-color: #2563eb;
}

.dispatch-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.detail-tabs {
  display: flex;
  gap: 4px;
  padding: 8px 24px 0;
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
}

.detail-tab-btn {
  padding: 8px 14px;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: #64748b;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}

.detail-tab-btn:hover {
  color: #0f172a;
}

.detail-tab-btn.active {
  color: #2563eb;
  border-bottom-color: #2563eb;
}

.position-banner {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 10px;
  padding: 12px 16px;
  margin-bottom: 20px;
  display: flex;
  align-items: center;
  gap: 12px;
}

.position-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #1d4ed8;
  flex-shrink: 0;
}

.position-details {
  flex: 1;
}

.position-path {
  font-size: 0.85rem;
  color: #1e40af;
  font-weight: 600;
  margin-bottom: 2px;
}

.position-label {
  font-size: 0.75rem;
  color: #3b82f6;
}

.position-locate-btn {
  flex-shrink: 0;
  font-size: 0.78rem;
  padding: 5px 10px;
}

.info-section,
.form-section {
  margin-bottom: 22px;
}

.section-label {
  font-size: 0.85rem;
  font-weight: 700;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin: 0 0 14px;
}

.section-header-flex {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.section-header-flex .section-label {
  margin-bottom: 0;
}

.info-grid,
.form-row {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 14px;
}

.info-item,
.form-group {
  display: flex;
  flex-direction: column;
  gap: 5px;
  position: relative;
}

.form-group {
  margin-bottom: 14px;
}

.info-item.full-width {
  grid-column: 1 / -1;
}

.info-item .label {
  font-size: 0.75rem;
  font-weight: 600;
  color: #94a3b8;
  text-transform: uppercase;
}

.info-item .value {
  font-size: 0.9rem;
  color: #1e293b;
  font-weight: 500;
}

.info-item .value.mono,
.sequence-text,
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.form-group label {
  font-size: 0.8rem;
  font-weight: 600;
  color: #475569;
}

.required {
  color: #dc2626;
}

.full-w {
  width: 100%;
}

.type-badge {
  display: inline-block;
  padding: 3px 9px;
  border-radius: 6px;
  font-size: 0.75rem;
  font-weight: 700;
}

.type-badge.dna {
  background: #dbeafe;
  color: #1e40af;
}

.type-badge.rna {
  background: #fce7f3;
  color: #be185d;
}

.type-badge.protein {
  background: #fef3c7;
  color: #92400e;
}

.sequence-text {
  margin: 0;
  font-size: 0.84rem;
  line-height: 1.6;
  color: #1e293b;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 180px;
  overflow-y: auto;
}

.metadata-section {
  background: #f8fafc;
  border-radius: 12px;
  padding: 16px;
  border: 1px solid #e2e8f0;
}

.sample-type-badge,
.type-tag {
  display: inline-flex;
  align-items: center;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  padding: 4px 10px;
  border-radius: 20px;
  font-size: 0.78rem;
  font-weight: 700;
  color: #475569;
}

.badge-group {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
}

.meta-tag {
  background: #dcfce7;
  color: #166534;
  font-size: 0.7rem;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 4px;
  border: 1px solid #bbf7d0;
}

.select-box-neo {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 9px 12px;
  font-size: 0.82rem;
  cursor: pointer;
  position: relative;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.select-box-neo:hover {
  border-color: #cbd5e1;
  background: #ffffff;
}

.select-box-neo .arrow {
  color: #94a3b8;
  font-size: 0.6rem;
  margin-left: 8px;
}

.dropdown-list {
  position: absolute;
  top: 110%;
  left: 0;
  right: 0;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  z-index: 100;
  max-height: 200px;
  overflow-y: auto;
  padding: 6px;
}

.dropdown-list .opt {
  padding: 8px 10px;
  font-size: 0.82rem;
  border-radius: 6px;
  cursor: pointer;
}

.dropdown-list .opt:hover {
  background: #f1f5f9;
  color: #2563eb;
}

.dropdown-list .opt.selected {
  color: #2563eb;
  font-weight: 700;
  background: #eff6ff;
}

.metadata-container {
  padding: 18px;
}

.divider {
  height: 1px;
  background: #e2e8f0;
  margin: 18px 0;
}

.view-mode .gene-db-section {
  background: #fdf2f8;
  border: 1px dashed #f9a8d4;
  border-radius: 12px;
  padding: 16px;
}

.btn-add-gene {
  padding: 6px 12px;
  background: #db2777;
  color: #ffffff;
  border: none;
  border-radius: 6px;
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
}

.btn-add-gene:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.inline-gene-form {
  background: #ffffff;
  border: 1px solid #fbcfe8;
  border-radius: 8px;
  padding: 12px;
  margin: 12px 0;
}

.form-grid-mini {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: 12px;
}

.mini-group label {
  display: block;
  font-size: 0.72rem;
  color: #64748b;
  margin-bottom: 4px;
}

.mini-actions {
  justify-content: flex-end;
  margin-top: 12px;
}

.gene-list,
.asset-list {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.gene-empty {
  text-align: center;
  font-size: 0.8rem;
  color: #94a3b8;
  padding: 12px;
}

.gene-item,
.asset-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  background: #ffffff;
  padding: 10px 14px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  gap: 12px;
}

.gene-badge {
  background: #db2777;
  color: #ffffff;
  font-size: 0.65rem;
  font-weight: 800;
  padding: 2px 6px;
  border-radius: 4px;
}

.gene-title-row {
  display: flex;
  flex-direction: column;
}

.gene-name {
  font-size: 0.85rem;
  font-weight: 700;
  color: #334155;
}

.gene-len {
  font-size: 0.7rem;
  color: #94a3b8;
}

.btn-gene-del {
  background: none;
  border: none;
  font-size: 0.75rem;
  color: #ef4444;
  cursor: pointer;
  padding: 2px 4px;
}

.mt-2 {
  margin-top: 8px;
}

.asset-tab-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.inline-asset-form {
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px;
}

.asset-form-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 10px;
}

.asset-item-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.asset-item-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.asset-item-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 0.76rem;
  color: #64748b;
}

.asset-chip {
  font-size: 0.7rem;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
}

.asset-chip.score {
  background: #dcfce7;
  color: #166534;
}

.asset-chip.status {
  background: #dbeafe;
  color: #1e40af;
}

.lysis-link-panel {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.lysis-link-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.lysis-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
}

.lysis-stat {
  font-size: 0.8rem;
  font-weight: 700;
  color: #334155;
}

.lysis-tip {
  font-size: 0.72rem;
  color: #94a3b8;
}

.lysis-link-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.lysis-link-info {
  flex: 1;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.lysis-direction {
  font-size: 0.68rem;
  font-weight: 800;
  padding: 2px 7px;
  border-radius: 999px;
  background: #ede9fe;
  color: #5b21b6;
}

.lysis-direction.host {
  background: #dcfce7;
  color: #166534;
}

.lysis-direction.nonlytic {
  background: #f1f5f9;
  color: #64748b;
}

.lysis-code {
  font-size: 0.72rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  color: #475569;
}

.lysis-species {
  font-size: 0.74rem;
  color: #64748b;
  font-style: italic;
}

.lysis-notes {
  font-size: 0.72rem;
  color: #94a3b8;
}

.link-bind-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.link-bind-select {
  flex: 1;
  min-width: 0;
}

.bind-task-btn {
  height: 36px;
  padding: 0 14px;
  flex-shrink: 0;
}
</style>
