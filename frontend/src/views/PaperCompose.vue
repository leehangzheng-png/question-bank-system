<!--
  组卷工作台：左「题库」完整题面 / 中 A4 成卷预览 / 右「试卷结构」可拉伸可收起。
  与旧 el-dialog 版本的契约保持不变（保存修改、移除、不限时、重新加载试卷、409 冲突、版本号 PUT），
  否则既有回归测试与操作习惯都会被破坏。
-->
<template>
  <div class="compose-page">
    <!-- 第一行：试卷信息 -->
    <div class="compose-bar">
      <el-button text :disabled="saving" @click="goBack">取消</el-button>
      <el-input v-model="form.title" placeholder="试卷标题" style="width: 190px" :disabled="saving" />
      <el-input v-model="form.description" placeholder="试卷描述（可选）" style="width: 200px" :disabled="saving" />
      <span class="lbl">时间(分钟)</span>
      <el-input-number v-model="form.time_limit" :min="1" :max="480" :disabled="saving"
        controls-position="right" style="width: 108px" />
      <el-button :disabled="saving" @click="form.time_limit = undefined">不限时</el-button>
      <span class="sp" />
      <span class="lbl">图片大小</span>
      <el-select v-model="imageScale" size="small" style="width: 92px" data-testid="image-scale"
        :disabled="saving" @change="onImageScaleChange">
        <el-option v-for="option in IMAGE_SCALES" :key="option.value" :label="option.label" :value="option.value" />
      </el-select>
      <span class="stat">题数 <b>{{ items.length }}</b></span>
      <span class="stat">总分 <b>{{ totalScore }}</b></span>
      <el-button type="primary" :loading="saving" :disabled="saveDisabled" @click="doSave">
        {{ isEdit ? '保存修改' : '创建试卷' }}
      </el-button>
      <el-button :disabled="saving || !isEdit" @click="exportVisible = true">导出</el-button>
    </div>

    <el-alert v-if="loadError || conflict" :closable="false" type="warning" class="compose-alert"
      :title="loadError ? '试卷加载失败，请重新加载后再编辑。' : '试卷已被修改，本地编辑仍保留；重新加载将替换本地编辑。'">
      <el-button :disabled="loading || saving" @click="reloadPaper">重新加载试卷</el-button>
    </el-alert>

    <div class="compose-body">
      <!-- 左：分类树（页内独立选中，点树只筛本页，不影响题库主页） -->
      <aside class="pane tree-pane">
        <div class="pane-h"><span class="h">分类</span><span class="sp" /><span class="stat">年级 › 章</span></div>
        <div class="pane-b tree-body">
          <SubjectTree v-model="chapterId" standalone />
        </div>
      </aside>

      <!-- 中：题目主体 -->
      <main class="pane list-pane">
        <div class="pane-h">
          <span class="h">题目</span>
          <span class="stat">{{ candidates.length }} 题</span>
          <span class="sp" />
        </div>
        <div class="pool-filters">
          <el-input v-model="keyword" placeholder="搜索题目" size="small" clearable
            @keyup.enter="searchQuestions" @clear="searchQuestions" />
          <div class="filter-row">
            <el-select v-model="filterType" placeholder="题型" size="small" clearable style="width: 92px"
              @change="searchQuestions">
              <el-option label="单选" :value="1" /><el-option label="多选" :value="2" />
              <el-option label="判断" :value="3" /><el-option label="填空" :value="4" />
              <el-option label="简答" :value="5" />
            </el-select>
            <el-select v-model="filterDiff" placeholder="难度" size="small" clearable style="width: 92px"
              @change="searchQuestions">
              <el-option v-for="i in 5" :key="i" :label="'难度 ' + i" :value="String(i)" />
            </el-select>
            <el-button size="small" @click="searchQuestions">搜索</el-button>
          </div>
        </div>
        <div class="list-body">
          <div v-for="q in candidates" :key="q.id" :class="['qcard', { inc: inPaper(q.id) }]"
            :data-qid="q.id" @click="onPoolClick(q)">
            <div class="qmeta">
              <span :class="['pill', 't' + q.type]">{{ typeName(q.type) }}</span>
              <span>难度 {{ q.difficulty }}</span>
              <span>#{{ q.id }}</span>
              <span v-if="q.subject_name">{{ q.subject_name }}</span>
            </div>
            <!-- 题干与选项按与题库列表同一套渲染：$…$ 交给 KaTeX，{{img:N}} 原位换成真图 -->
            <div class="qstem"><InlineQuestionText :text="q.content" :images="q.images || []" compact /></div>
            <div v-if="q.options && q.options.length" class="qopts">
              <div v-for="(opt, i) in q.options" :key="i">
                <span class="olabel">{{ optionLabel(i) }}&nbsp;</span><InlineQuestionText :text="stripOptionLabel(opt)" :images="q.images || []" compact />
              </div>
            </div>
            <div class="qfoot">
              <span v-if="inPaper(q.id)" class="added">已在卷中 · 第 {{ paperNo(q.id) }} 题 · 点击定位</span>
              <span class="sp" />
              <el-button v-if="!inPaper(q.id)" size="small" type="primary" plain :disabled="bad"
                data-testid="pick" title="加入试卷" @click.stop="addQuestion(q.id)">选择</el-button>
              <el-button v-else size="small" data-testid="unpick" :disabled="saving"
                title="从试卷撤下这道题" @click.stop="removeFromPaper(q.id)">取消</el-button>
            </div>
          </div>
          <div v-if="!candidates.length" class="empty">没有符合条件的题目</div>
        </div>
      </main>

      <!-- 右：页签（预览 / 结构），可拖宽、可收起 -->
      <aside :class="['pane', 'rail', { collapsed: !railOpen }]" :style="railOpen ? { width: railWidth + 'px' } : {}">
        <div class="rail-grip" title="拖动调整组卷栏宽度，双击复位"
          @mousedown="startResize" @dblclick="railWidth = 560" />
        <!-- 收起态：整条就是一个按钮。有边框/底色/箭头/悬停反馈，才看得出它还能点 -->
        <button v-if="!railOpen" type="button" class="rail-strip" data-testid="expand-rail"
          title="展开组卷栏（也可以拖动左边缘调宽）" aria-label="展开组卷栏" @click="railOpen = true">
          <span class="rail-strip-inner">
            <span class="chev" aria-hidden="true">«</span>
            <span class="vt">组卷</span>
            <span class="num">{{ items.length }} 题</span>
            <span class="hint" aria-hidden="true">展开</span>
          </span>
        </button>
        <template v-else>
          <div class="pane-h">
            <span class="h">组卷</span>
            <el-button-group size="small">
              <el-button :type="railTab === 'preview' ? 'primary' : 'default'" data-testid="tab-preview"
                @click="railTab = 'preview'">预览</el-button>
              <el-button :type="railTab === 'struct' ? 'primary' : 'default'" data-testid="tab-struct"
                @click="railTab = 'struct'">结构</el-button>
            </el-button-group>
            <span class="sp" />
            <el-button size="small" text bg title="收起组卷栏（收起后点右侧「组卷」条可再展开）"
              data-testid="collapse-rail" @click="railOpen = false">收起 »</el-button>
          </div>

          <template v-if="railTab === 'preview'">
            <div class="preview-bar">
              <span class="stat">共 {{ pageCount }} 页 · A4</span>
              <span class="sp" />
              <el-button-group size="small">
                <el-button :type="zoomMode === 'fit' ? 'primary' : 'default'" @click="zoomMode = 'fit'">适应</el-button>
                <el-button :type="zoomMode === '1' ? 'primary' : 'default'" @click="zoomMode = '1'">100%</el-button>
              </el-button-group>
            </div>
            <div class="pane-b preview-body" ref="canvasBody">
              <div class="paperwrap">
                <!-- 后端分页图优先：与导出逐页一致 -->
                <template v-if="pageImages.length">
                  <div v-for="(encoded, pi) in pageImages" :key="'srv-' + pi" class="sheet sheet-rendered">
                    <img class="sheet-page" :src="'data:image/png;base64,' + encoded" :alt="'第 ' + (pi + 1) + ' 页'" />
                    <div class="pfoot">第 {{ pi + 1 }} 页 / 共 {{ pageImages.length }} 页</div>
                  </div>
                </template>
                <template v-else>
                <div v-for="(page, pi) in pages" :key="pi" class="sheet" :style="sheetStyle">
                  <PaperBlockView v-for="b in blocks.slice(page.start, page.end)" :key="b.key" :block="b" />
                  <div class="pfoot">第 {{ pi + 1 }} 页 / 共 {{ pages.length }} 页</div>
                </div>
                </template>
                <div v-if="!items.length" class="sheet placeholder" :style="sheetStyle">
                  <PaperBlockView v-for="b in blocks.slice(0, pages[0] ? pages[0].end : blocks.length)"
                    :key="b.key" :block="b" />
                  <div class="pfoot">第 1 页 / 共 1 页</div>
                </div>
              </div>
            </div>
          </template>

          <template v-else>
            <div class="pane-b">
              <div v-if="!items.length" class="empty">还没有选题。中栏点「加入试卷」，题目会按题型自动归入大题。</div>
              <div v-for="sec in groupedSections" :key="sec.key" class="sec">
                <div class="sec-h">
                  <b>{{ sec.no }}、{{ sec.name }}</b>
                  <span class="sub">共 {{ sec.rows.length }} 小题{{ sec.uniform ? '，每小题 ' + sec.score0 + ' 分' : '' }}，共 {{ sec.sum }} 分</span>
                  <span class="bulk" @click="bulkScore(sec)">统一 {{ sec.def }} 分</span>
                </div>
                <div v-for="row in sec.rows" :key="row.index"
                  :class="['item', { sel: selected === row.index, dragging: dragIndex === row.index, dragover: dragOverIndex === row.index }]"
                  :data-index="row.index" draggable="true"
                  @click="select(row.index)" @dragstart="onDragStart($event, row.index)"
                  @dragover.prevent="onDragOver(row.index)" @dragleave="onDragLeave(row.index)"
                  @drop.prevent="onDrop($event, row.index)" @dragend="clearDrag">
                  <span class="drag-handle" title="按住拖动排序">⠿</span>
                  <span class="no">{{ row.nth }}</span>
                  <span class="tx"><MathText :text="plain(row.content)" /></span>
                  <input class="sc" type="number" min="0" max="100" :value="items[row.index].score"
                    :disabled="saving" @click.stop @change="setScore(row.index, $event)" />
                  <span class="ops">
                    <button title="上移" @click.stop="move(row.index, -1)">↑</button>
                    <button title="下移" @click.stop="move(row.index, 1)">↓</button>
                    <button aria-label="移除" title="移除" :disabled="saving" @click.stop="remove(row.index)">✕</button>
                  </span>
                </div>
              </div>
            </div>
          </template>
        </template>
      </aside>
    </div>
    <!-- 隐藏测量容器：宽度与内边距必须与 .sheet 完全一致 -->
    <div class="measure-host" ref="measureHost" :style="imageVarStyle">
      <PaperBlockView v-for="b in blocks" :key="'m-' + b.key" :block="b" />
    </div>

    <PaperExportDialog v-model="exportVisible" :paper-id="paperId" :paper-title="form.title" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { isAxiosError } from 'axios'
import { ElMessage, ElMessageBox } from 'element-plus'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import MathText from '@/components/MathText.vue'
import PaperBlockView, { type PaperBlock } from '@/components/PaperBlockView.vue'
import PaperExportDialog from '@/components/PaperExportDialog.vue'
import { stripOptionLabel } from '@/utils/optionText'
import { IMAGE_SCALES, SCALE_PREVIEW, readImageScale, writeImageScale, type PaperImageScale } from '@/utils/paperImageScale'
import SubjectTree from '@/components/SubjectTree.vue'
import { getQuestions, getQuestion, type QuestionListItem } from '@/api/questions'
import { getFavoriteItems, type FavoriteItem } from '@/api/favorites'
import { createPaper, updatePaper, getPaper, previewPaperPages, type PaperCreate } from '@/api/papers'

const route = useRoute()
const router = useRouter()
const paperId = computed<number | null>(() => {
  const raw = route.params.id
  const id = Number(Array.isArray(raw) ? raw[0] : raw)
  return Number.isFinite(id) && id > 0 ? id : null
})
const isEdit = computed(() => paperId.value !== null)
const bad = ref(false)

const typeNames: Record<number, string> = { 1: '单选', 2: '多选', 3: '判断', 4: '填空', 5: '简答' }
const SECTIONS = [
  { key: 'choice', name: '选择题', types: [1, 2], def: 3 },
  { key: 'judge', name: '判断题', types: [3], def: 2 },
  { key: 'blank', name: '填空题', types: [4], def: 4 },
  { key: 'essay', name: '解答题', types: [5], def: 10 },
]
const CN = ['一', '二', '三', '四', '五', '六']

const form = ref({ title: '', description: '', time_limit: undefined as number | undefined })
interface Item { qid: number; score: number; content: string; type: number
  options?: string[] | null; images?: (string | undefined)[]; difficulty?: number; subject_name?: string | null }
const items = ref<Item[]>([])
const loadedVersion = ref<number | null>(null)
const loading = ref(false)
const saving = ref(false)
const loadError = ref(false)
const conflict = ref(false)
const exportVisible = ref(false)
let generation = 0

const candidates = ref<QuestionListItem[]>([])
const keyword = ref('')
const filterType = ref<number | null>(null)
const filterDiff = ref<string | null>(null)
let searchGeneration = 0

const railOpen = ref(true)
const railWidth = ref(560)
// 右栏：预览 / 结构 二选一（Q1B）
const railTab = ref<'preview' | 'struct'>('preview')
// 分类树选中：页内独立，不改题库主页的筛选（Q4A）
const chapterId = ref<number | null>(null)
const zoomMode = ref<'fit' | '1' | '0.75'>('fit')
const canvasBody = ref<HTMLElement | null>(null)
const measureHost = ref<HTMLElement | null>(null)
const canvasWidth = ref(0)
const selected = ref<number | null>(null)

const totalScore = computed(() => items.value.reduce((sum, it) => sum + (Number(it.score) || 0), 0))
const saveDisabled = computed(() => saving.value || loading.value || loadError.value || conflict.value
  || (isEdit.value && loadedVersion.value === null))

const sectionOf = (type: number) => SECTIONS.find(s => s.types.includes(type)) ?? SECTIONS[0]

const groupedSections = computed(() => {
  const out: { key: string; no: string; name: string; def: number; rows: { index: number; nth: number; content: string }[]
    sum: number; uniform: boolean; score0: number }[] = []
  let order = 0
  for (const sec of SECTIONS) {
    const rows: { index: number; nth: number; content: string }[] = []
    items.value.forEach((it, index) => {
      if (sectionOf(it.type).key === sec.key) rows.push({ index, nth: rows.length + 1, content: it.content })
    })
    if (!rows.length) continue
    const scores = rows.map(r => Number(items.value[r.index].score) || 0)
    out.push({
      key: sec.key, no: CN[order++] ?? '一', name: sec.name, def: sec.def, rows,
      sum: scores.reduce((a, b) => a + b, 0),
      uniform: scores.every(s => s === scores[0]), score0: scores[0],
    })
  }
  return out
})

/* ---------- 成卷块 + 真实分页 ---------- */
const SHEET_HEIGHT = 1123
const PAD_Y = 56
const FOOTER = 34

const blocks = computed<PaperBlock[]>(() => {
  const out: PaperBlock[] = []
  const title = form.value.title.trim() || '未命名试卷'
  const minutes = form.value.time_limit
  out.push({ key: 'title', kind: 'title', text: title })
  out.push({ key: 'meta', kind: 'meta', text: '（满分 ' + totalScore.value + ' 分' + (minutes ? '　考试时间 ' + minutes + ' 分钟' : '') + '）' })
  out.push({ key: 'info', kind: 'info', text: '班级：____________　　姓名：____________　　学号：__________　　得分：________' })
  let no = 0
  for (const sec of groupedSections.value) {
    const scores = sec.rows.map(r => Number(items.value[r.index].score) || 0)
    const uniform = sec.uniform
    out.push({
      key: 'sec-' + sec.key, kind: 'section',
      text: sec.no + '、' + sec.name + '（共 ' + sec.rows.length + ' 小题'
        + (uniform ? '，每小题 ' + scores[0] + ' 分' : '') + '，共 ' + sec.sum + ' 分）',
    })
    for (const row of sec.rows) {
      const it = items.value[row.index]
      no += 1
      out.push({
        key: 'q-' + row.index + '-' + it.qid, kind: 'question', no,
        content: it.content, images: it.images || [], options: it.options || undefined, type: it.type,
      })
    }
  }
  return out
})

const pages = ref<{ start: number; end: number }[]>([{ start: 0, end: 0 }])
// 后端按导出器排版出的分页图；有值时直接显示它（所见即所得），
// 没有（接口失败/仍在生成）就退回按块高估算的 DOM 预览。
const pageImages = ref<string[]>([])
const pageCount = computed(() => pageImages.value.length || pages.value.length)
let previewToken = 0
let previewTimer: ReturnType<typeof setTimeout> | null = null

async function refreshServerPreview() {
  const token = ++previewToken
  try {
    const response = await previewPaperPages({
      title: form.value.title.trim() || '未命名试卷',
      total_score: totalScore.value,
      time_limit_minutes: form.value.time_limit ?? null,
      image_scale: imageScale.value,
      questions: items.value.map(item => ({
        content: item.content || '',
        options: item.options ?? null,
        images: item.images ?? null,
        type: item.type ?? 1,
        score: Number(item.score) || 0,
      })),
    })
    if (token !== previewToken) return
    // apiClient 的拦截器只校验 code，不拆包：真正的负载在 response.data.data
    const payload = (response as any)?.data?.data
    pageImages.value = Array.isArray(payload?.pages) && payload.pages.length ? payload.pages : []
  } catch {
    if (token === previewToken) pageImages.value = []
  }
}

function scheduleServerPreview() {
  // 只在「预览」页签可见时才请求：结构页签下屏幕上看不到预览，
  // 没必要为每次编辑付一次服务端排版（长卷要 0.3s+ 几百 KB）。
  if (railTab.value !== 'preview') return
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(() => { void refreshServerPreview() }, 350)
}
// 连续增删题目会并发触发分页；用代次号保证只有最后一次测量生效，
// 否则旧的一次可能后完成，把 pages 写成对不上当前 blocks 的范围（表现为空页/空白）。
let paginateToken = 0
let paginateTimer: ReturnType<typeof setTimeout> | null = null

function schedulePaginate() {
  if (paginateTimer) clearTimeout(paginateTimer)
  paginateTimer = setTimeout(() => { void paginate() }, 60)
}

async function paginate() {
  const token = ++paginateToken
  await nextTick()
  if (token !== paginateToken) return
  const host = measureHost.value
  const usable = SHEET_HEIGHT - PAD_Y * 2 - FOOTER
  // 块高连同上下 margin 一起算：预览的块用 padding 排间距，但外层若有 margin
  // getBoundingClientRect 不计入，会和 PDF 的实际流量差出几像素一页。
  const heights = host
    ? Array.from(host.children).map(child => {
      const el = child as HTMLElement
      const style = getComputedStyle(el)
      return el.getBoundingClientRect().height
        + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0)
    })
    : []
  const ranges: { start: number; end: number }[] = []
  let start = 0
  while (start < blocks.value.length) {
    let sum = 0
    let end = start
    while (end < blocks.value.length && sum + (heights[end] ?? 0) <= usable) {
      sum += heights[end] ?? 0
      end += 1
    }
    if (end === start) end = start + 1 // 单块超高也要前进，否则死循环
    ranges.push({ start, end })
    start = end
  }
  if (token !== paginateToken) return
  const total = blocks.value.length
  // 去掉空页，并把范围夹在当前块数内：删题之后旧范围可能指向空切片
  const cleaned = ranges
    .map(range => ({ start: Math.min(range.start, total), end: Math.min(range.end, total) }))
    .filter(range => range.end > range.start)
  pages.value = cleaned.length ? cleaned : [{ start: 0, end: 0 }]
}

// 图片大小档位：与导出共用同一份设置（localStorage），预览立刻跟着变
const imageScale = ref<PaperImageScale>(readImageScale())
function onImageScaleChange(value: PaperImageScale) {
  writeImageScale(value)
}
// 图片上限必须先落到「隐藏测量容器」上，再谈分页：
// 少了这两个变量，测量容器里的图按 240px 兜底撑高，块高被高估，页尾就留出空白。
const imageVarStyle = computed(() => {
  const size = SCALE_PREVIEW[imageScale.value]
  return {
    '--inline-image-max-width': size.maxWidth + 'px',
    '--inline-image-max-height': size.maxHeight + 'px',
  }
})
const sheetStyle = computed(() => ({ zoom: appliedZoom.value, ...imageVarStyle.value }))

const appliedZoom = computed(() => {
  if (zoomMode.value === 'fit') {
    const avail = canvasWidth.value - 32
    return avail > 0 ? Math.min(1, avail / 794) : 1
  }
  return Number(zoomMode.value)
})

watch(chapterId, () => { void searchQuestions() })
watch(blocks, () => { schedulePaginate(); scheduleServerPreview() }, { deep: true })
watch(imageScale, () => { scheduleServerPreview() })
// 切回预览页签时立刻补一次（期间可能在结构页签里改过卷）
watch(railTab, tab => { if (tab === 'preview') scheduleServerPreview() })
watch(zoomMode, () => { void paginate() })

/* ---------- 加载 ---------- */
function reset() {
  generation += 1
  form.value = { title: '', description: '', time_limit: undefined }
  items.value = []
  candidates.value = []
  loadedVersion.value = null
  loadError.value = false
  conflict.value = false
  loading.value = false
  saving.value = false
  selected.value = null
}

async function init() {
  generation += 1
  const current = generation
  loadError.value = false
  conflict.value = false
  loading.value = true
  try {
    if (paperId.value !== null) {
      const { data: { data: paper } } = await getPaper(paperId.value)
      if (current !== generation) return
      form.value = {
        title: paper.title,
        description: paper.description ?? '',
        time_limit: paper.time_limit_minutes ?? undefined,
      }
      items.value = (paper.questions || []).map(q => ({
        qid: q.qid, score: q.score, content: q.content, type: q.type,
        options: (q as { options?: string[] | null }).options ?? null,
        images: (q as { images?: (string | undefined)[] }).images ?? [],
      }))
      loadedVersion.value = paper.version
    }
  } catch {
    if (current === generation) loadError.value = true
  } finally {
    if (current === generation) loading.value = false
  }
  if (current === generation) {
    await searchQuestions()
    await paginate()
  }
}

async function reloadPaper() {
  if (saving.value || loading.value) return
  if (conflict.value) {
    try {
      await ElMessageBox.confirm('重新加载会替换当前本地编辑，是否继续？', '重新加载试卷',
        { confirmButtonText: '重新加载', cancelButtonText: '取消', type: 'warning' })
    } catch { return }
  }
  reset()
  await init()
}

/* ---------- 题库 ---------- */
async function searchQuestions() {
  const current = ++searchGeneration
  try {
    const res = await getQuestions({
      page: 1,
      page_size: 50,
      // 组卷要逐题看全：默认列表只给前 100 字且不含选项
      with_detail: true,
      // 左树选中的年级/章：后端按整棵子树展开
      ...(chapterId.value !== null ? { subject_id: chapterId.value } : {}),
      ...(keyword.value ? { keyword: keyword.value } : {}),
      ...(filterType.value ? { type: filterType.value } : {}),
      ...(filterDiff.value ? { difficulty: filterDiff.value } : {}),
    } as Parameters<typeof getQuestions>[0])
    if (current !== searchGeneration) return
    candidates.value = res.data.data.items
  } catch { /* 拦截器已提示 */ }
}

const inPaper = (qid: number) => items.value.some(it => it.qid === qid)

async function addQuestion(qid: number) {
  if (inPaper(qid)) { // 禁止重复（已确认的产品规则）
    select(items.value.findIndex(it => it.qid === qid))
    return
  }
  if (items.value.length >= 100) { ElMessage.warning('每份试卷最多100道题'); return }
  const listed = candidates.value.find(q => q.id === qid)
  let detail: Item = { qid, score: sectionOf(listed?.type ?? 1).def, content: listed?.content ?? '', type: listed?.type ?? 1 }
  try {
    const res = await getQuestion(qid)
    const q = res.data.data
    detail = { qid, score: sectionOf(q.type).def, content: q.content, type: q.type,
      options: q.options, images: q.images as (string | undefined)[], difficulty: q.difficulty,
      subject_name: (q as { subject_name?: string | null }).subject_name ?? null }
  } catch { /* 取详情失败就先用列表数据，至少不丢题 */ }
  items.value.push(detail)
  select(items.value.length - 1)
  // Q5A：加入后立刻让用户看到卷面变化——页签布局下等价于切回「预览」
  railOpen.value = true
  railTab.value = 'preview'
  await paginate()
}

function onPoolClick(q: QuestionListItem) {
  if (inPaper(q.id)) select(items.value.findIndex(it => it.qid === q.id))
  else void addQuestion(q.id)
}

function select(index: number | null) {
  if (index === null || index < 0) return
  selected.value = index
  void nextTick(() => {
    const row = document.querySelector('[data-index="' + index + '"]')
    row?.scrollIntoView({ block: 'nearest' })
  })
}

/* ---------- 结构编辑 ---------- */
function setScore(index: number, event: Event) {
  const value = Number((event.target as HTMLInputElement).value)
  items.value[index].score = Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : 0
  void paginate()
}

function remove(index: number) {
  items.value.splice(index, 1)
  selected.value = null
  void paginate()
}

/** 中栏「取消」：按 qid 把这道题从卷里撤掉（结构页签里的 ✕ 是同一件事的另一入口）。 */
function removeFromPaper(qid: number) {
  const index = items.value.findIndex(it => it.qid === qid)
  if (index >= 0) remove(index)
}

/** 这道题在本卷里的序号（1 基），让中栏能直接看到"已选第几题"。 */
function paperNo(qid: number) {
  const index = items.value.findIndex(it => it.qid === qid)
  return index < 0 ? 0 : index + 1
}

function move(index: number, delta: number) {
  const target = index + delta
  if (target < 0 || target >= items.value.length) return
  if (sectionOf(items.value[index].type).key !== sectionOf(items.value[target].type).key) return
  const [moved] = items.value.splice(index, 1)
  items.value.splice(target, 0, moved)
  selected.value = target
  void paginate()
}

function bulkScore(sec: { def: number; rows: { index: number }[] }) {
  for (const row of sec.rows) items.value[row.index].score = sec.def
  void paginate()
}

const dragIndex = ref<number | null>(null)
const dragOverIndex = ref<number | null>(null)

function onDragStart(event: DragEvent, index: number) {
  dragIndex.value = index
  event.dataTransfer?.setData('text/plain', String(index))
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
}

function onDragOver(index: number) {
  if (dragIndex.value !== null && dragIndex.value !== index) dragOverIndex.value = index
}

function onDragLeave(index: number) {
  if (dragOverIndex.value === index) dragOverIndex.value = null
}

function clearDrag() {
  dragIndex.value = null
  dragOverIndex.value = null
}

function onDrop(event: DragEvent, index: number) {
  const from = Number(event.dataTransfer?.getData('text/plain'))
  clearDrag()
  if (!Number.isFinite(from) || from === index) return
  if (sectionOf(items.value[from].type).key !== sectionOf(items.value[index].type).key) return
  const [moved] = items.value.splice(from, 1)
  items.value.splice(index, 0, moved)
  selected.value = index
  void paginate()
}

/* ---------- 结构栏拉伸 ---------- */
function startResize(event: MouseEvent) {
  event.preventDefault()
  const rail = (event.currentTarget as HTMLElement).closest('.rail') as HTMLElement | null
  const right = rail ? rail.getBoundingClientRect().right : window.innerWidth
  const move = (e: MouseEvent) => {
    railWidth.value = Math.max(380, Math.min(860, right - e.clientX))
  }
  const up = () => {
    document.removeEventListener('mousemove', move)
    document.removeEventListener('mouseup', up)
  }
  document.addEventListener('mousemove', move)
  document.addEventListener('mouseup', up)
}

/* ---------- 保存 ---------- */
function goBack() {
  void router.push('/papers')
}

async function doSave() {
  if (saveDisabled.value) return
  if (!form.value.title.trim()) { ElMessage.warning('请输入试卷标题'); return }
  if (items.value.some(it => !Number.isFinite(it.score) || it.score < 0 || it.score > 100)) {
    ElMessage.warning('配分必须为0到100的数字')
    return
  }
  const current = generation
  saving.value = true
  const payload: PaperCreate = {
    title: form.value.title.trim(),
    description: form.value.description || null,
    question_ids_order: items.value.map(it => ({ qid: it.qid, score: it.score })),
    time_limit_minutes: form.value.time_limit ?? null,
  }
  try {
    if (paperId.value !== null && loadedVersion.value !== null) {
      await updatePaper(paperId.value, { ...payload, version: loadedVersion.value })
    } else {
      await createPaper(payload)
    }
    if (current !== generation) return
    ElMessage.success(isEdit.value ? '已更新' : '试卷已创建')
  } catch (error) {
    if (current === generation && isAxiosError(error) && error.response?.status === 409) conflict.value = true
  } finally {
    if (current === generation) saving.value = false
  }
}

/* ---------- 尺寸观察 ---------- */
let observer: ResizeObserver | null = null
function bindCanvasObserver() {
  observer?.disconnect()
  const node = canvasBody.value
  if (!node) return
  // 页签切换会销毁并重建预览容器：必须重新观察，否则宽度停在 0，缩放回落到 100% 并溢出
  canvasWidth.value = node.clientWidth
  observer = new ResizeObserver(entries => { canvasWidth.value = entries[0].contentRect.width })
  observer.observe(node)
}

watch([railTab, railOpen], () => { void nextTick(bindCanvasObserver) })

/** 从「我的收藏」一键组卷：把收藏夹里的题预填进新试卷（最多 100 题，配分按题型默认）。 */
async function prefillFromFavoriteFolder() {
  if (paperId.value !== null) return
  const raw = route.query.favorite_folder_id
  const folderId = Number(Array.isArray(raw) ? raw[0] : raw)
  if (!Number.isInteger(folderId) || folderId <= 0) return
  const rows: FavoriteItem[] = []
  try {
    let pageNo = 1
    while (rows.length < 100) {
      const res = await getFavoriteItems(folderId, pageNo, 100)
      const data = res.data.data
      rows.push(...data.items)
      if (!data.items.length || rows.length >= data.total) break
      pageNo += 1
    }
  } catch { return }
  if (!rows.length) { ElMessage.info('这个收藏夹还没有题目'); return }
  const existing = new Set(items.value.map(item => item.qid))
  for (const row of rows.slice(0, 100)) {
    if (existing.has(row.question_id)) continue
    items.value.push({
      qid: row.question_id, score: sectionOf(row.type).def, content: row.content, type: row.type,
      options: row.options, images: row.images || [], difficulty: row.difficulty,
      subject_name: row.subject_name,
    })
  }
  railOpen.value = true
  railTab.value = 'preview'
  await paginate()
  ElMessage.success('已从收藏夹带入 ' + items.value.length + ' 道题')
  void router.replace({ path: route.path })
}

// 图片/公式是异步解码的：测高时它们可能还是 0 高，量完才撑开。
// 用 ResizeObserver 盯住测量容器，内容真正变化后再分一次页。
let measureObserver: ResizeObserver | null = null

onMounted(async () => {
  bindCanvasObserver()
  if (measureHost.value && typeof ResizeObserver !== 'undefined') {
    measureObserver = new ResizeObserver(() => { schedulePaginate() })
    measureObserver.observe(measureHost.value)
  }
  await init()
  await prefillFromFavoriteFolder()
})
onBeforeUnmount(() => {
  generation += 1
  searchGeneration += 1
  observer?.disconnect()
  measureObserver?.disconnect()
  measureObserver = null
  if (paginateTimer) { clearTimeout(paginateTimer); paginateTimer = null }
  if (previewTimer) { clearTimeout(previewTimer); previewTimer = null }
  previewToken += 1
})

function typeName(type: number) { return typeNames[type] ?? '未知' }
function optionLabel(index: number) { return String.fromCharCode(65 + index) + '.' }
/** 列表与结构卡片里把图片占位符换成人能读的标记；卷面仍用原始文本交给 PaperBlockView 渲染真图。 */
function plain(text: string) { return (text || '').replace(/\{\{img:(\d+)\}\}/g, '[图$1]') }
</script>

<style scoped>
.compose-page { display: flex; flex-direction: column; height: 100%; min-height: 0; background: var(--color-bg-base); }
.compose-bar { display: flex; align-items: center; gap: 8px; padding: 8px 12px; background: var(--color-bg-surface);
  border-bottom: 1px solid var(--color-border); flex-wrap: wrap; flex: 0 0 auto; }
.compose-bar .lbl { font-size: var(--text-sm); color: var(--color-text-secondary); white-space: nowrap; }
.compose-bar .stat { font-size: var(--text-sm); color: var(--color-text-secondary); white-space: nowrap; }
.compose-bar .stat b { color: var(--color-text-primary); }
.compose-bar .sp { flex: 1; }
.compose-alert { margin: 8px 12px 0; }
.compose-body { flex: 1; display: flex; min-height: 0; min-width: 0; padding-top: 8px; }
.pane { display: flex; flex-direction: column; min-height: 0; min-width: 0; background: var(--color-bg-surface); }
.pane-h { display: flex; align-items: center; gap: 8px; padding: 7px 10px;
  border-bottom: 1px solid var(--color-border); flex: 0 0 auto; }
.pane-h .h { font-size: var(--text-sm); font-weight: 600; color: var(--color-text-secondary); }
.pane-h .sp { flex: 1; }
.pane-h .stat { font-size: var(--text-sm); color: var(--color-text-tertiary); }
.pane-b { flex: 1; overflow: auto; padding: 10px; min-height: 0; }

.tree-pane { width: 244px; flex: 0 0 auto; border-right: 1px solid var(--color-border); }
.tree-body { padding: 6px 8px; }
.list-pane { flex: 1; min-width: 0; }
.list-body { flex: 1; overflow: auto; padding: 10px; min-height: 0; }
.pool-filters { margin-bottom: 8px; display: flex; flex-direction: column; gap: 6px; }
.filter-row { display: flex; gap: 6px; align-items: center; }
.qcard { border: 1px solid var(--color-border); border-radius: 9px; padding: 8px 10px; margin-bottom: 8px;
  cursor: pointer; background: var(--color-bg-surface); }
.qcard:hover { border-color: var(--color-primary); }
.qcard.inc { background: color-mix(in srgb, var(--color-primary) 6%, var(--color-bg-surface)); }
.qmeta { display: flex; gap: 6px; align-items: center; font-size: var(--text-xs); color: var(--color-text-tertiary);
  margin-bottom: 4px; flex-wrap: wrap; }
.pill { border-radius: 5px; padding: 0 6px; font-size: var(--text-xs); white-space: nowrap; }
.pill.t1 { background: color-mix(in srgb, var(--color-primary) 14%, var(--color-bg-surface)); color: var(--color-primary); }
.pill.t2 { background: color-mix(in srgb, #9333ea 14%, var(--color-bg-surface)); color: color-mix(in srgb, #9333ea 85%, var(--color-text-primary)); }
.pill.t3 { background: var(--color-success-light); color: var(--color-success); }
.pill.t4 { background: var(--color-warning-light); color: var(--color-warning); }
.pill.t5 { background: var(--color-danger-light); color: var(--color-danger); }
.qstem { font-size: var(--text-sm); line-height: 1.7; color: var(--color-text-primary); white-space: pre-wrap; }
.qopts { margin: 4px 0 0 2px; font-size: var(--text-sm); color: var(--color-text-secondary); line-height: 1.6; }
.qopts .olabel { color: var(--color-text-tertiary); }
.qfoot { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
.qfoot .sp { flex: 1; }
.added { font-size: var(--text-xs); color: var(--color-text-tertiary); }
.empty { color: var(--color-text-tertiary); font-size: var(--text-sm); text-align: center; padding: 26px 8px; }

.preview-bar { display: flex; align-items: center; gap: 8px; padding: 5px 10px;
  border-bottom: 1px solid var(--color-border-light); flex: 0 0 auto; }
.preview-body { padding: 10px; background: var(--color-bg-hover); display: flex; justify-content: center; }
.paperwrap { padding: 16px; display: flex; flex-direction: column; align-items: center; gap: 16px; }
.sheet-rendered { padding: 0; overflow: hidden; }
.sheet-page { display: block; width: 100%; height: auto; }
.sheet { width: 794px; height: 1123px; background: #fff; padding: 56px 62px; position: relative;
  /* 图片上限与 PDF/Word 导出同口径：版心（670×1011px）的 80% 宽、20% 高 */
  --inline-image-max-width: 536px; --inline-image-max-height: 202px;
  box-shadow: 0 6px 20px rgba(15, 23, 42, .12); overflow: hidden; flex: 0 0 auto; }
.sheet .pfoot { position: absolute; bottom: 14px; left: 0; right: 0; text-align: center;
  font-size: 11px; color: #666; }

.rail { flex: 0 0 auto; position: relative; border-left: 1px solid var(--color-border); background: var(--color-bg-surface); }
.rail.collapsed { width: 46px; background: var(--color-bg-base); }
.rail-grip { position: absolute; left: -5px; top: 0; bottom: 0; width: 10px; cursor: col-resize; z-index: 5; }
.rail-grip::after { content: ''; position: absolute; left: 4px; top: 50%; transform: translateY(-50%);
  width: 2px; height: 34px; border-radius: 2px; background: var(--color-border); transition: all .16s ease; }
.rail-grip:hover { background: rgba(79, 70, 229, .10); }
.rail-grip:hover::after { background: var(--color-primary); height: 64px; width: 3px; }
/* 收起态：整条可点，内容装在一个看得见的竖向按钮里——边框/底色/箭头/悬停/按下/键盘焦点都要有反应 */
.rail-strip { display: flex; flex-direction: column; align-items: center; padding: 8px 4px;
  width: 100%; flex: 1 1 auto; min-height: 0; border: 0; background: transparent; font: inherit; color: inherit; cursor: pointer; }
.rail-strip-inner { display: flex; flex-direction: column; align-items: center; gap: 8px; width: 100%;
  padding: 9px 0 11px; border: 1px solid var(--color-border); border-radius: 10px; background: var(--color-bg-base);
  box-shadow: 0 1px 2px rgba(15, 23, 42, .04);
  transition: background-color .16s ease, border-color .16s ease, box-shadow .16s ease; }
.rail-strip .chev { color: var(--color-primary); font-size: 17px; line-height: 1; transition: transform .16s ease; }
.rail-strip .vt { writing-mode: vertical-rl; font-size: var(--text-sm); color: var(--color-text-secondary); letter-spacing: .12em; }
.rail-strip .num { font-size: var(--text-xs); color: var(--color-primary); background: var(--color-primary-light); border-radius: 9px; padding: 1px 5px;
  line-height: 1.5; white-space: nowrap; }
.rail-strip .hint { writing-mode: vertical-rl; font-size: var(--text-xs); color: var(--color-primary); letter-spacing: .18em; }
.rail-strip:hover .rail-strip-inner { background: linear-gradient(180deg, var(--color-primary-light), var(--color-bg-base));
  border-color: var(--color-primary); box-shadow: 0 4px 12px rgba(79, 70, 229, .16); }
.rail-strip:hover .chev { transform: translateX(-2px); }
.rail-strip:active .rail-strip-inner { transform: scale(.97); }
.rail-strip:focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; border-radius: 12px; }

.sec { margin-bottom: 10px; }
.sec-h { display: flex; align-items: center; gap: 6px; font-size: var(--text-sm); color: var(--color-text-secondary);
  padding: 4px 2px; border-bottom: 1px dashed var(--color-border); flex-wrap: wrap; }
.sec-h b { color: var(--color-text-primary); }
.sec-h .sub { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.sec-h .bulk { margin-left: auto; font-size: var(--text-xs); color: var(--color-primary); cursor: pointer; }
.item { display: flex; gap: 6px; align-items: flex-start; padding: 6px 7px; border: 1px solid transparent;
  border-radius: 8px; background: var(--color-bg-surface); margin-top: 5px; cursor: grab; }
.item:hover { border-color: var(--color-border); }
.item.dragging { opacity: .45; }
.item.dragover { border-color: var(--color-primary); box-shadow: 0 0 0 2px var(--color-primary-light); }
.item .drag-handle { color: var(--color-text-tertiary); cursor: grab; flex: 0 0 auto; user-select: none; }
.item.sel { border-color: var(--color-primary); background: var(--color-primary-light); }
.item .no { font-size: var(--text-xs); color: var(--color-text-tertiary); width: 16px; flex: 0 0 auto; padding-top: 2px; }
.item .tx { flex: 1; min-width: 0; font-size: var(--text-sm); color: var(--color-text-secondary);
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.item .sc { width: 48px; flex: 0 0 auto; border: 1px solid var(--color-border); border-radius: 6px;
  padding: 1px 3px; font-size: var(--text-sm); text-align: center; }
.item .ops { display: flex; flex-direction: column; gap: 1px; flex: 0 0 auto; }
.item .ops button { border: 0; background: transparent; color: var(--color-text-tertiary);
  font-size: var(--text-xs); cursor: pointer; padding: 0 2px; }
.item .ops button:hover { color: var(--color-danger); }

.measure-host { position: absolute; left: -99999px; top: 0; width: 794px; padding: 56px 62px;
  visibility: hidden; pointer-events: none; }
</style>