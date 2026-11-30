<template>
  <div class="question-manage">
    <PageHeader
      :title="pageTitle"
      :subtitle="pageSubtitle"
      breadcrumb="题库"
    />
    <!-- Filter Bar -->
    <div class="filter-bar">
      <el-input
        v-model="searchKeyword"
        :placeholder="searchMode === 'semantic' ? '用自然语言描述题目...' : '搜索题目...'"
        clearable
        @keyup.enter="doSearch"
        @clear="doSearch"
      >
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>

      <el-radio-group v-model="searchMode" size="small" @change="doSearch">
        <el-radio-button value="keyword">关键词</el-radio-button>
        <el-radio-button value="semantic">语义</el-radio-button>
      </el-radio-group>

      <span class="filter-label">题型：</span>
      <el-select v-model="filterType" placeholder="全部" clearable style="width: 100px" @change="doSearch">
        <el-option label="全部" :value="(null as any)" />
        <el-option label="单选" :value="1" />
        <el-option label="多选" :value="2" />
        <el-option label="判断" :value="3" />
        <el-option label="填空" :value="4" />
        <el-option label="简答" :value="5" />
      </el-select>

      <!-- 窄屏：难度/答案/收藏夹/标签收进「更多筛选」，筛选栏不再折成两行占掉一屏 -->
      <el-button v-if="filterNarrow" class="more-filters-btn" :type="extraFilterCount ? 'primary' : 'default'"
        plain data-testid="more-filters" @click="showMoreFilters = !showMoreFilters">
        <span>更多筛选{{ extraFilterCount ? '（' + extraFilterCount + '）' : '' }}</span>
        <span class="caret" aria-hidden="true">{{ showMoreFilters ? '▴' : '▾' }}</span>
      </el-button>

      <div v-show="!filterNarrow || showMoreFilters" :class="['filter-more', { 'filter-more--panel': filterNarrow }]"
        data-testid="filter-more">
        <span class="filter-label">难度：</span>
        <el-checkbox-group v-model="filterDifficulty" @change="doSearch">
          <el-checkbox :value="1" label="易" />
          <el-checkbox :value="2" label="较易" />
          <el-checkbox :value="3" label="中" />
          <el-checkbox :value="4" label="较难" />
          <el-checkbox :value="5" label="难" />
        </el-checkbox-group>

        <span class="filter-label">答案：</span>
        <el-select v-model="filterAnswerStatus" placeholder="全部状态" clearable style="width: 140px" @change="doSearch">
          <el-option label="未知（待补全）" value="unknown" />
          <el-option label="已确认" value="confirmed" />
        </el-select>
        <span class="filter-label">收藏夹：</span>
        <el-select v-model="filterFavoriteId" placeholder="全部收藏" clearable filterable
          style="width: 160px" data-testid="favorite-filter" @change="doSearch">
          <el-option v-for="folder in favorites.folders" :key="folder.id"
            :label="folder.name + '（' + folder.items_count + '）'" :value="folder.id" />
        </el-select>
        <span class="filter-label">标签：</span>
        <el-select
          v-model="filterTagIds"
          multiple
          filterable
          collapse-tags
          collapse-tags-tooltip
          placeholder="选择标签"
          style="width: 220px"
          data-testid="tag-filter"
          @change="doSearch"
        >
          <el-option v-for="t in tagList" :key="t.id" :label="t.name" :value="t.id" />
        </el-select>
        <el-button v-if="extraFilterCount" size="small" text type="primary" data-testid="clear-more-filters"
          @click="clearExtraFilters">清除更多筛选</el-button>
      </div>
    </div>

    <div v-if="appStore.currentSubjectId !== null" class="semantic-status" role="status">
      当前科目：{{ appStore.currentSubjectName }}（仅此科目，编号 {{ appStore.currentSubjectId }}）
    </div>
    <div v-if="searchMode === 'semantic'" class="semantic-status" role="status">
      最多 100 条匹配结果，按相关度排序；翻页使用本次结果。
      <span v-if="semanticMessage">{{ semanticMessage }}</span>
    </div>

    <div v-if="activeFilterChips.length" class="active-filters" data-testid="active-filters">
      <span class="active-filters-label">已选</span>
      <el-tag v-for="chip in activeFilterChips" :key="chip.key" size="small" closable
        @close="clearFilterChip(chip.key)">{{ chip.label }}</el-tag>
      <button type="button" class="clear-filters" @click="clearAllFilters">清除全部</button>
    </div>

    <!-- Table -->
    <div class="question-table-wrap" ref="tableWrapRef">
      <p v-if="narrowTable" class="narrow-hint" role="status" data-testid="narrow-hint">
        窄屏布局：答案状态、难度、标签并到题目上方显示；窗口可用宽度到 1300px 以上恢复独立列。
      </p>
      <el-table
        :data="questions"
        style="width: 100%"
        @row-click="onRowClick"
        v-loading="loading"
        @selection-change="onSelectionChange"
        ref="tableRef"
      >
        <el-table-column type="selection" width="44" />
        <el-table-column prop="id" label="#" width="68" />
        <el-table-column label="题型" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="typeColor(row.type)">{{ typeName(row.type) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!narrowTable && showAnswerStatus" label="答案状态" width="136">
          <template #default="{ row }">
            <el-tag size="small" :type="answerStateType(row)">{{ answerStateText(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!narrowTable && showDifficulty" label="难度" width="112">
          <template #default="{ row }">
            <el-rate :model-value="row.difficulty" :max="5" disabled size="small" />
          </template>
        </el-table-column>
        <el-table-column prop="content" label="题目内容" :min-width="narrowTable ? 320 : 460">
          <template #default="{ row }">
            <div class="question-content-cell">
              <!-- 窄屏：把被折叠的答案状态/难度/标签并到题目上方，信息不丢、也不用横向滚动 -->
              <div v-if="narrowTable" class="question-meta-cell" data-testid="row-meta">
                <span v-if="showAnswerStatus" class="meta-item">
                  <el-tag size="small" :type="answerStateType(row)" data-testid="meta-answer-status">{{ answerStateText(row) }}</el-tag>
                </span>
                <span v-if="showDifficulty" class="meta-item" data-testid="meta-difficulty">
                  <span class="meta-label">难度</span>
                  <el-rate :model-value="row.difficulty" :max="5" disabled size="small" />
                </span>
                <span v-if="showTags" class="meta-item meta-tags" data-testid="meta-tags">
                  <el-tag v-for="name in (row.tag_names || [])" :key="name" size="small" class="meta-tag">{{ name }}</el-tag>
                  <span v-if="!(row.tag_names || []).length" class="meta-empty">未打标签</span>
                </span>
              </div>
              <!-- 主页要么不展示，要么完整展示：题干不截断，{{img:N}} 原位换成真图 -->
              <InlineQuestionText :text="row.content || ''" :images="row.images || []" compact lazy :thumb="320" />
              <div v-if="row.options && row.options.length" class="question-options-cell">
                <div v-for="(opt, i) in row.options" :key="i" class="option-row">
                  <span class="option-label">{{ optionLabel(Number(i)) }}</span>
                  <InlineQuestionText :text="stripOptionLabel(opt)" :images="row.images || []" compact lazy :thumb="320" />
                </div>
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column v-if="searchMode === 'semantic'" label="相关度" width="112">
          <template #default="{ row }">
            <el-progress :percentage="Math.round((row._score || 0) * 100)" :stroke-width="6" />
          </template>
        </el-table-column>
        <el-table-column v-if="!narrowTable && showTags" label="标签" width="190">
          <template #default="{ row }">
            <div class="tag-cell">
              <el-tag v-for="name in (row.tag_names || [])" :key="name" size="small" class="tag-item">{{ name }}</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column v-if="showFavorite" label="收藏" width="68" align="center">
          <template #default="{ row }">
            <FavoriteButton :question-id="row.id" />
          </template>
        </el-table-column>
        <el-table-column v-if="isBankAdmin()" label="操作" width="136" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click.stop="editQuestion(row.id)">编辑</el-button>
            <el-button size="small" type="danger" plain @click.stop="deleteQuestionById(row.id)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <!-- Pagination -->
      <div class="pagination-bar">
        <div>
          <el-button v-if="isBankAdmin()" size="small" :disabled="selectedIds.length === 0" @click="batchDelete" type="danger">
            批量删除 ({{ selectedIds.length }})
          </el-button>
          <el-button size="small" :disabled="selectedIds.length === 0 || analyzing || !!pendingAnalysis" @click="batchAnalyze" :loading="analyzing">
            🧠 AI 分析 ({{ selectedIds.length }})
          </el-button>
          <el-checkbox v-model="selectAll" @change="onSelectAll" class="ml-md">全选</el-checkbox>
        </div>
        <div style="display: flex; align-items: center; gap: 8px">
          <span class="text-secondary text-base">共 {{ total }} 条</span>
          <el-button size="small" :disabled="loading" @click="loadQuestions">刷新结果</el-button>
          <el-pagination
            v-model:current-page="page"
            :page-size="pageSize"
            :total="total"
            :disabled="loading"
            :page-sizes="[10, 20, 50, 100]"
            layout="prev, pager, next, sizes"
            @current-change="onPageChange"
            @size-change="onPageSizeChange"
          />
        </div>
      </div>
      <div v-if="pendingAnalysis && !analyzing" role="alert" class="mt-md">
        原批 {{ pendingAnalysis.question_ids.length }} 道题目的分析结果尚待确认。重试会保留原题目和请求；科目建议仅供参考。
        <el-button size="small" @click="retryAnalysis">重试原批分析</el-button>
      </div>
    </div>

    <!-- Question Detail -->
    <QuestionDetail
      v-model="detailVisible"
      :question-id="detailQuestionId"
      @edit="onDetailEdit"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch, onMounted, onBeforeUnmount, inject, type Ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import PageHeader from '@/components/PageHeader.vue'
import FavoriteButton from '@/components/FavoriteButton.vue'
import QuestionDetail from '@/components/QuestionDetail.vue'
import { useFavoritesStore } from '@/stores/favorites'
import { usePreferencesStore } from '@/stores/preferences'
import { optionLabel, stripOptionLabel } from '@/utils/optionText'
import { getQuestions, deleteQuestion, batchDeleteQuestions, semanticSearch, type QuestionListItem } from '@/api/questions'
import axios from 'axios'
import { batchAnalyze as batchAnalyzeApi, type AnalysisApplyRequest } from '@/api/analyze'
import type { ApiResponse } from '@/api/client'
import { getAuthUserId } from '@/utils/exportTaskStorage'
import { newAnalysisRequestId, readAnalysisRequest, saveAnalysisRequest } from '@/utils/analysisRequestStorage'
import { getTags, type TagItem } from '@/api/tags'
import { useAppStore } from '@/stores/app'
import { isBankAdmin } from '@/utils/bankPermissions'
import { questionListParams, normalizeQuestionFilter, type QuestionFilter } from '@/api/questionFilters'
import { createLatestRequest } from '@/utils/latestRequest'
import { readQuestionQuery, saveQuestionQuery } from '@/utils/questionQueryStorage'
import { onMetadataChange } from '@/utils/metadataChanges'
import { useElementWidth } from '@/utils/elementWidth'

const appStore = useAppStore()
const favorites = useFavoritesStore()
const preferences = usePreferencesStore()
const queryOwner = getAuthUserId()
const restoredQuery = readQuestionQuery(queryOwner)
if (appStore.queryOwner !== queryOwner) {
  appStore.resetFilters()
  appStore.currentSubjectId = restoredQuery?.filters.subject_id ?? null
  appStore.currentSubjectName = appStore.currentSubjectId ? `科目 #${appStore.currentSubjectId}` : '全部'
  appStore.queryOwner = queryOwner
}
const refreshKey = inject<Ref<number>>('refreshKey', ref(0))

// Inject edit handler from layout
const openEditDialog = inject<(id: number | null) => void>('openEditDialog', () => {})

// Data
type QuestionRow = Pick<QuestionListItem, 'id' | 'type' | 'content' | 'difficulty' | 'subject_id' | 'answer_status' | 'tag_names'> & {
  /** 语义搜索结果自带图片；列表行的 images 只在 with_detail 时才有，故可为 null */
  images?: string[] | null
  /** 同上：只有 with_detail 的列表行带选项（主页要完整展示题目） */
  options?: string[] | null
  _score?: number
}
const questions = ref<QuestionRow[]>([])
const semanticRows = ref<QuestionRow[]>([])
const semanticMessage = ref('')
const tagList = ref<TagItem[]>([])
const loading = ref(false)
const listReads = createLatestRequest()
const tagReads = createLatestRequest()
let disposed = false
onBeforeUnmount(() => {
  disposed = true; listReads.invalidate(); tagReads.invalidate()
  appStore.semanticResultIds = null
  clearSelection()
})
const total = ref(0)

const pageTitle = computed(() => appStore.currentSubjectId !== null
  ? `${appStore.currentSubjectName}题目`
  : '题库')
const pageSubtitle = computed(() => `共 ${total.value} 道题 · 支持搜索、筛选与批量操作`)
const tableRef = ref()
const tableWrapRef = ref<HTMLElement | null>(null)

// Search / filter
const searchKeyword = ref(restoredQuery?.filters.keyword ?? '')
const searchMode = ref<'keyword' | 'semantic'>(restoredQuery?.mode ?? 'keyword')
const filterType = ref<number | null>(restoredQuery?.filters.type ?? null)
const restoredDifficulty = restoredQuery?.filters.difficulty
const filterDifficulty = ref<number[]>(Array.isArray(restoredDifficulty) ? restoredDifficulty : [])
const filterTagIds = ref<number[]>(restoredQuery?.filters.tag_ids ?? [])
const filterFavoriteId = ref<number | null>(restoredQuery?.filters.favorite_folder_ids?.[0] ?? null)
const filterAnswerStatus = ref<'unknown' | 'confirmed' | null>(restoredQuery?.filters.answer_status ?? null)
let activeFilters: QuestionFilter = restoredQuery?.filters ?? {}

// 宽版全部列需要 1294px（44+68+80+136+112+460+190+68+136），语义模式再加 112px 的相关度列。
// 本机 1366/1280 屏的表格区只有 1098/1012px，硬撑的结果是「收藏」被固定的操作列盖住、
// 标签溢出列边界。装不下就换窄版：折叠答案状态/难度/标签三个独立列，把它们并到题目单元格
// 上方，信息不丢也不用横向滚动。
const NARROW_TABLE_MARGIN = 6
const wrapWidth = useElementWidth(tableWrapRef,
  typeof window === 'undefined' ? 1600 : window.innerWidth)
const wideTableWidth = computed(() => 1294 + (searchMode.value === 'semantic' ? 112 : 0))
const narrowTable = computed(() => wrapWidth.value > 0
  && wrapWidth.value < wideTableWidth.value + NARROW_TABLE_MARGIN)
const showAnswerStatus = computed(() => !preferences.prefs.hiddenColumns.includes('answer_status'))
const showDifficulty = computed(() => !preferences.prefs.hiddenColumns.includes('difficulty'))
const showTags = computed(() => !preferences.prefs.hiddenColumns.includes('tags'))
const showFavorite = computed(() => !preferences.prefs.hiddenColumns.includes('favorite'))
watch(narrowTable, () => { void nextTick(() => tableRef.value?.doLayout?.()) })

// 筛选栏比表格更吃宽度：难度 5 个勾选 + 答案 + 收藏夹 + 标签，全铺开要 ~1527px（实测）。
// 窄屏把它们收进「更多筛选」，筛选栏回到一行（1280 下 106px → 62px），不再吃掉一屏顶部空间。
const FILTER_NARROW_WIDTH = 1560
const filterNarrow = computed(() => wrapWidth.value > 0 && wrapWidth.value < FILTER_NARROW_WIDTH)
const showMoreFilters = ref(false)
const extraFilterCount = computed(() => filterDifficulty.value.length
  + (filterAnswerStatus.value ? 1 : 0) + (filterFavoriteId.value ? 1 : 0) + filterTagIds.value.length)

const difficultyLabels: Record<number, string> = { 1: '易', 2: '较易', 3: '中', 4: '较难', 5: '难' }
const activeFilterChips = computed(() => {
  const chips: { key: string; label: string }[] = []
  if (filterType.value !== null) chips.push({ key: 'type', label: '题型：' + typeName(filterType.value) })
  if (filterDifficulty.value.length) chips.push({
    key: 'difficulty', label: '难度：' + filterDifficulty.value.map(v => difficultyLabels[v]).join('、'),
  })
  if (filterAnswerStatus.value) chips.push({
    key: 'answer', label: '答案：' + (filterAnswerStatus.value === 'confirmed' ? '已确认' : '未知'),
  })
  if (filterFavoriteId.value) {
    const folder = favorites.folders.find(item => item.id === filterFavoriteId.value)
    if (folder) chips.push({ key: 'favorite', label: '收藏夹：' + folder.name })
  }
  if (filterTagIds.value.length) chips.push({ key: 'tags', label: '标签：' + filterTagIds.value.length + ' 项' })
  return chips
})

function clearFilterChip(key: string) {
  if (key === 'type') filterType.value = null
  if (key === 'difficulty') filterDifficulty.value = []
  if (key === 'answer') filterAnswerStatus.value = null
  if (key === 'favorite') filterFavoriteId.value = null
  if (key === 'tags') filterTagIds.value = []
  doSearch()
}

function clearAllFilters() {
  filterType.value = null
  filterDifficulty.value = []
  filterAnswerStatus.value = null
  filterFavoriteId.value = null
  filterTagIds.value = []
  doSearch()
}

function clearExtraFilters() {
  filterDifficulty.value = []
  filterAnswerStatus.value = null
  filterFavoriteId.value = null
  filterTagIds.value = []
  doSearch()
}

// Pagination
const page = ref(restoredQuery?.page ?? 1)
const pageSize = ref(restoredQuery?.pageSize ?? 10)
let handledPage = page.value
const selectedIds = ref<number[]>([])
const selectAll = ref(false)
const analyzing = ref(false)
const analysisOwner = getAuthUserId()
const pendingAnalysis = ref<AnalysisApplyRequest | null>(isBankAdmin() ? readAnalysisRequest(analysisOwner) : null)

const typeNames: Record<number, string> = { 1: '单选', 2: '多选', 3: '判断', 4: '填空', 5: '简答' }
const typeColors: Record<number, string> = { 1: 'primary', 2: 'success', 3: 'warning', 4: 'info', 5: 'danger' }

function typeName(t: number) { return typeNames[t] || '未知' }

function answerStateText(row: QuestionRow) {
  return row.answer_status === 'unknown' ? '未知（待补全）'
    : row.answer_status === 'confirmed' ? '已确认' : '详情查看'
}
function answerStateType(row: QuestionRow): 'warning' | 'info' {
  return row.answer_status === 'unknown' ? 'warning' : 'info'
}
function typeColor(t: number): 'primary' | 'success' | 'warning' | 'info' | 'danger' {
  return (typeColors[t] || 'info') as 'primary' | 'success' | 'warning' | 'info' | 'danger'
}

onMounted(() => {
  loadTags()
  void favorites.loadFolders()
  loadQuestions()
})

// 语义搜索没有收藏夹维度：切换过去时清掉该条件，避免"看起来筛了其实没筛"
watch(searchMode, mode => {
  if (mode === 'semantic' && filterFavoriteId.value !== null) {
    filterFavoriteId.value = null
    ElMessage.info('语义搜索暂不支持按收藏夹筛选，已清除该条件')
  }
})

// Watch for refresh signals
watch(() => refreshKey.value, () => loadQuestions())
const stopMetadata = onMetadataChange(change => {
  if (change.deletedTagId !== undefined) {
    filterTagIds.value = filterTagIds.value.filter(id => id !== change.deletedTagId)
  }
  if (change.tags) void loadTags()
  if (change.questions) void loadQuestions()
})
onBeforeUnmount(stopMetadata)

// Watch subject change
watch(() => appStore.currentSubjectId, () => {
  page.value = 1
  loadQuestions()
})

async function loadTags() {
  const request = tagReads.begin()
  try {
    const res = await getTags()
    if (!disposed && request.isCurrent()) tagList.value = res.data.data || []
  } catch { /* handled */ }
}

function captureFilters(): QuestionFilter {
  return normalizeQuestionFilter({ keyword: searchKeyword.value, type: filterType.value || null,
    subject_id: appStore.currentSubjectId, difficulty: filterDifficulty.value, tag_ids: filterTagIds.value,
    favorite_folder_ids: filterFavoriteId.value ? [filterFavoriteId.value] : undefined,
    answer_status: filterAnswerStatus.value })
}
function syncFilterContext(filters: QuestionFilter) {
  appStore.searchMode = searchMode.value
  appStore.searchKeyword = filters.keyword || ''
  appStore.filterType = filters.type ?? null
  appStore.filterDifficulty = Array.isArray(filters.difficulty) ? [...filters.difficulty]
    : filters.difficulty == null ? [] : [filters.difficulty]
  appStore.filterTagIds = [...(filters.tag_ids || [])]
  appStore.filterFavoriteIds = [...(filters.favorite_folder_ids || [])]
  appStore.filterAnswerStatus = filters.answer_status ?? null
}

function persistQuery() {
  saveQuestionQuery(queryOwner, { mode: searchMode.value, filters: activeFilters,
    page: page.value, pageSize: pageSize.value })
}

function clearSelection() {
  tableRef.value?.clearSelection()
  selectedIds.value = []
  appStore.selectedQuestionIds = []
  selectAll.value = false
}

function showSemanticPage() {
  page.value = Math.max(1, Math.min(page.value, Math.ceil(semanticRows.value.length / pageSize.value)))
  handledPage = page.value
  clearSelection()
  questions.value = semanticRows.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value)
  if (questions.value.length) void favorites.loadStatus(questions.value.map(row => row.id))
  persistQuery()
}

async function loadQuestions() {
  if (disposed || getAuthUserId() !== queryOwner) return
  const request = listReads.begin()
  handledPage = page.value
  const filters = captureFilters()
  if (searchMode.value === 'semantic') filters.keyword = (filters.keyword || '').trim()
  activeFilters = filters
  syncFilterContext(filters)
  persistQuery()
  clearSelection()
  appStore.semanticResultIds = null
  // Keep the previous total while loading: zeroing it makes el-pagination emit
  // an unsolicited page-one change and cancels the intended page request.
  semanticRows.value = []; questions.value = []
  semanticMessage.value = ''
  const queryLength = Array.from(filters.keyword || '').length
  if (searchMode.value === 'semantic' && (queryLength < 2 || queryLength > 500)) {
    semanticMessage.value = '语义查询需要 2–500 个字符'
    page.value = handledPage = 1
    total.value = 0
    loading.value = false
    return
  }
  loading.value = true
  try {
    if (searchMode.value === 'semantic') {
      const res = await semanticSearch({ query: filters.keyword || '', top_k: 100,
        subject_id: filters.subject_id ?? undefined, type: filters.type ?? undefined,
        difficulty: filters.difficulty, tag_ids: filters.tag_ids, answer_status: filters.answer_status }, request.signal)
      if (!request.isCurrent() || getAuthUserId() !== queryOwner) return
      const data = res.data.data
      if (!Array.isArray(data) || data.length > 100 ||
          data.some(row => !Number.isSafeInteger(row.question_id) || row.question_id <= 0 || !Number.isFinite(row.score)) ||
          new Set(data.map(row => row.question_id)).size !== data.length) throw new Error('语义结果格式无效，请重试搜索')
      semanticRows.value = data.map(row => ({ id: row.question_id, content: row.content,
        type: row.type, difficulty: row.difficulty, subject_id: row.subject_id,
        answer_status: row.answer_status, tag_names: (row.tags || []).map(tag => tag.name), images: row.images, _score: row.score }))
      total.value = data.length
      semanticMessage.value = res.data.msg
      appStore.semanticResultIds = data.map(row => row.question_id)
      showSemanticPage()
      return
    }
    const params = questionListParams(filters, { page: page.value, page_size: pageSize.value })
    // 主页要完整看到题干与图片：默认列表只给前 100 字、且不带 images/options
    const res = await getQuestions({ ...params, with_detail: true }, request.signal)
    if (!request.isCurrent() || getAuthUserId() !== queryOwner) return
    const data = res.data.data
    questions.value = data?.items || []
    if (questions.value.length) void favorites.loadStatus(questions.value.map(row => row.id))
    if (!data?.total) page.value = handledPage = 1
    total.value = data?.total || 0
  } catch (error: unknown) {
    // The API client reports current failures; superseded reads are cancelled silently.
    if (request.isCurrent() && getAuthUserId() === queryOwner) {
      page.value = handledPage = 1
      questions.value = []; total.value = 0
      if (searchMode.value === 'semantic') semanticMessage.value = error instanceof Error ? error.message : '语义搜索失败，请重试'
    }
  } finally {
    if (request.isCurrent()) loading.value = false
  }
}

function doSearch() {
  page.value = 1
  loadQuestions()
}

function onPageChange() {
  if (loading.value || page.value === handledPage) return
  handledPage = page.value
  if (searchMode.value === 'semantic') showSemanticPage()
  else loadQuestions()
}

function onPageSizeChange(size: number) {
  pageSize.value = size
  page.value = 1
  if (searchMode.value === 'semantic') showSemanticPage()
  else loadQuestions()
}

const detailVisible = ref(false)
const detailQuestionId = ref<number | null>(null)

function onRowClick(row: QuestionRow) {
  detailQuestionId.value = row.id
  detailVisible.value = true
}

function onDetailEdit(id: number) {
  if (!isBankAdmin()) return
  openEditDialog(id)
}

function editQuestion(id: number) {
  if (!isBankAdmin()) return
  openEditDialog(id)
}

async function deleteQuestionById(id: number) {
  if (!isBankAdmin()) return
  try {
    await ElMessageBox.confirm('确定要删除这道题目吗？', '确认删除', { type: 'warning' })
    if (!isBankAdmin()) return
    await deleteQuestion(id)
    ElMessage.success('已删除')
    loadQuestions()
  } catch { /* cancelled or error */ }
}

function onSelectionChange(selection: QuestionRow[]) {
  selectedIds.value = selection.map(i => i.id)
  // 同步到 store，供导出对话框「手动勾选」范围使用
  appStore.selectedQuestionIds = [...selectedIds.value]
  selectAll.value = selection.length > 0 && selection.length === questions.value.length
}

function onSelectAll(val: boolean | string | number) {
  val = Boolean(val)
  tableRef.value?.clearSelection()
  if (val) for (const row of questions.value) tableRef.value?.toggleRowSelection(row, true)
}

async function batchDelete() {
  if (!isBankAdmin()) return
  if (selectedIds.value.length === 0) return
  try {
    await ElMessageBox.confirm(
      `确定要删除选中的 ${selectedIds.value.length} 道题目吗？此操作会自动备份。`,
      '批量删除',
      { type: 'warning', confirmButtonText: '确定删除' }
    )
    if (!isBankAdmin()) return
    await batchDeleteQuestions(selectedIds.value)
    ElMessage.success(`已删除 ${selectedIds.value.length} 道题目`)
    selectedIds.value = []
    selectAll.value = false
    loadQuestions()
  } catch { /* cancelled or error */ }
}

async function batchAnalyze() {
  if (selectedIds.value.length === 0 || analyzing.value || pendingAnalysis.value) return
  if (selectedIds.value.length > 20) { ElMessage.warning('每批最多分析 20 道题目'); return }
  const request = isBankAdmin()
    ? { question_ids: [...selectedIds.value], apply: true as const, request_id: newAnalysisRequestId(), subject_policy: 'preserve' as const }
    : { question_ids: [...selectedIds.value], apply: false as const }
  if (request.apply) {
    pendingAnalysis.value = request
    if (!saveAnalysisRequest(analysisOwner, request)) ElMessage.warning('无法保存重试请求，请保持本页打开直至确认结果')
  }
  await sendAnalysis(request)
}

async function retryAnalysis() {
  if (pendingAnalysis.value && !analyzing.value) await sendAnalysis(pendingAnalysis.value)
}

async function sendAnalysis(request: AnalysisApplyRequest | { question_ids: number[]; apply: false }) {
  if (getAuthUserId() !== analysisOwner || disposed) return
  analyzing.value = true
  try {
    const res = await batchAnalyzeApi(request)
    if (disposed || getAuthUserId() !== analysisOwner) return
    const data = res.data.data
    if (request.apply) {
      pendingAnalysis.value = null
      saveAnalysisRequest(analysisOwner, null)
      await loadTags()
    }
    ElMessage.success(request.apply ? `AI 分析完成：新增 ${data.applied_tags} 个标签关联，科目建议仅供参考` : 'AI 分析完成（仅查看，不修改题库）')
    loadQuestions()
  } catch (error: unknown) {
    if (disposed || getAuthUserId() !== analysisOwner) return
    const response = axios.isAxiosError<ApiResponse<{ retryable?: boolean } | null>>(error) ? error.response : undefined
    if (request.apply && response && ([400, 403, 404, 422].includes(response.status) ||
        (response.status === 409 && response.data.data?.retryable === false))) {
      pendingAnalysis.value = null
      saveAnalysisRequest(analysisOwner, null)
    }
    ElMessage.error((error instanceof Error ? error.message : '') || response?.data.msg || 'AI 分析响应未确认，请使用原批请求重试')
  } finally {
    if (!disposed) analyzing.value = false
  }
}

</script>

<style scoped>
.question-manage { max-width: 1600px; margin: 0 auto; }
.semantic-status {
  margin: -4px 0 12px;
  color: var(--color-text-secondary);
  font-size: var(--text-xs);
}
.active-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin: -2px 0 12px;
}
.active-filters-label { color: var(--color-text-tertiary); font-size: var(--text-xs); margin-right: 2px; }
.clear-filters {
  border: 0;
  background: transparent;
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  padding: 2px 4px;
  cursor: pointer;
}
.clear-filters:hover { color: var(--color-primary); }
.filter-bar {
  margin-bottom: 12px;
  padding: 10px 12px;
  background: var(--color-bg-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-sm);
}
.question-table-wrap {
  background: var(--color-bg-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-sm);
  padding: 0 0 10px;
}
.question-table-wrap :deep(.el-table__header th) {
  background: var(--color-bg-base);
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  font-weight: 600;
  padding: 10px 0;
}
.question-table-wrap :deep(.el-table td.el-table__cell) { padding: 13px 0; }
.question-table-wrap :deep(.el-table__row:hover > td.el-table__cell) { background: var(--color-bg-hover); }
.question-table-wrap :deep(.el-table::before) { display: none; }
.pagination-bar {
  margin-top: 12px;
  padding: 0 12px;
}
.narrow-hint {
  margin: 10px 12px 8px;
  padding: 6px 9px;
  border-radius: 6px;
  background: var(--color-bg-base);
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
}
/* 宽屏时让这些控件直接参与筛选栏的自动换行（和折叠前完全一致的排布） */
.filter-bar .filter-more { display: contents; }
/* 窄屏展开时变成独立一行，不挤占搜索框那一行 */
.filter-bar .filter-more--panel { display: flex; flex-wrap: wrap; align-items: center;
  gap: var(--space-md); flex: 1 1 100%; }
.filter-bar .more-filters-btn .caret { margin-left: 6px; font-size: var(--text-xs); }
.question-content-cell { line-height: 1.7; word-break: break-word; }
/* 窄屏把难度/答案状态/标签并到题目上方：先看到判定信息，再读题干 */
.question-meta-cell { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 10px; margin-bottom: 6px;
  font-size: var(--text-xs); color: var(--color-text-secondary); }
.question-meta-cell .meta-item { display: inline-flex; align-items: center; gap: 4px; }
.question-meta-cell .meta-label { color: var(--color-text-tertiary); }
.question-meta-cell :deep(.el-rate) { height: 18px; }
.question-meta-cell .meta-tag {
  max-width: none;
  height: auto;
  overflow: visible;
  white-space: normal;
  line-height: 1.45;
  padding-top: 2px;
  padding-bottom: 2px;
}
.question-meta-cell .meta-tag :deep(.el-tag__content) {
  overflow: visible;
  text-overflow: clip;
  white-space: normal;
  word-break: break-word;
}
.meta-empty { color: var(--color-text-tertiary); }
.tag-cell { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 4px; }
.tag-cell .tag-item {
  max-width: 100%;
  height: auto;
  overflow: visible;
  white-space: normal;
  line-height: 1.45;
  padding-top: 2px;
  padding-bottom: 2px;
}
.tag-cell .tag-item :deep(.el-tag__content) {
  overflow: visible;
  text-overflow: clip;
  white-space: normal;
  word-break: break-word;
}
.question-content-cell :deep(.katex) { font-size: 0.95em; }
.question-options-cell { margin-top: 4px; font-size: var(--text-sm); color: var(--color-text-secondary); }
.question-options-cell .option-row { display: flex; gap: 4px; align-items: flex-start; }
.question-options-cell .option-label { flex: 0 0 auto; color: var(--color-text-tertiary); }
</style>
