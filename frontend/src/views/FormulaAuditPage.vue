<template>
  <div class="formula-audit">
    <header class="page-head">
      <div>
        <h2>公式体检</h2>
        <p class="sub">检查五类常见公式问题：定界符没配对、空公式、花括号不配对、命令后粘连字母、伸缩括号无效。</p>
      </div>
      <el-button type="primary" :loading="loading" data-testid="run-audit" @click="run(1)">开始体检</el-button>
    </header>

    <section class="card filter-card">
      <span class="label">范围</span>
      <el-switch :model-value="onlyCurrentSubject" :disabled="appStore.currentSubjectId === null"
        data-testid="only-subject" @change="value => { onlyCurrentSubject = Boolean(value); run(1) }" />
      <span class="hint">{{ appStore.currentSubjectId === null
        ? '先在「题库」页选定科目，这里才能按科目过滤'
        : '只看当前科目：' + appStore.currentSubjectName }}</span>
      <span class="label">题型</span>
      <el-select v-model="filterType" placeholder="全部" clearable style="width: 110px" data-testid="audit-type"
        @change="run(1)">
        <el-option label="全部" :value="(null as any)" />
        <el-option label="单选" :value="1" />
        <el-option label="多选" :value="2" />
        <el-option label="判断" :value="3" />
        <el-option label="填空" :value="4" />
        <el-option label="简答" :value="5" />
      </el-select>
      <span class="label">只看</span>
      <el-select v-model="filterKind" placeholder="全部问题" clearable style="width: 150px" data-testid="audit-kind"
        @change="run(1)">
        <el-option v-for="(label, key) in KIND_LABELS" :key="key" :label="label" :value="key" />
      </el-select>
      <span class="spacer" />
      <span class="hint">扫描 {{ summary.scanned_questions }} 题 · 含公式 {{ summary.formula_questions }} 题 · 检查 {{ summary.scanned_fields }} 个字段</span>
    </section>

    <section class="summary-row">
      <div class="stat card" data-testid="issue-total">
        <span class="num" :class="{ bad: summary.issue_count > 0 }">{{ summary.issue_count }}</span>
        <span class="cap">问题</span>
      </div>
      <div v-for="(label, key) in KIND_LABELS" :key="key" class="stat card" :data-testid="'kind-' + key">
        <span class="num" :class="{ bad: (summary.by_kind[key] || 0) > 0 }">{{ summary.by_kind[key] || 0 }}</span>
        <span class="cap">{{ label }}</span>
      </div>
    </section>

    <section class="card table-card">
      <el-table :data="items" v-loading="loading" empty-text=" " data-testid="audit-table">
        <el-table-column prop="question_id" label="题号" width="90" />
        <el-table-column prop="field_label" label="位置" width="90" />
        <el-table-column label="类型" width="130">
          <template #default="{ row }">
            <el-tag size="small" :type="row.kind === 'unclosed' ? 'danger' : 'warning'">{{ row.kind_label }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="detail" label="说明" min-width="180" />
        <el-table-column label="片段" min-width="320">
          <template #default="{ row }">
            <code class="snippet">{{ row.snippet }}</code>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button size="small" @click="openQuestion(row.question_id)">打开题目</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div class="pager">
        <span class="hint">共 {{ total }} 条</span>
        <el-pagination v-model:current-page="page" :page-size="pageSize" :total="total"
          layout="prev, pager, next" @current-change="run" />
      </div>
      <p v-if="!loading && total === 0 && scanned" class="clear" data-testid="audit-clear">
        本次范围内未发现这五类常见问题；不代表所有公式都能正确渲染。
      </p>
    </section>

    <p class="limits">
      说明：这里检查上面五类常见问题。其他 KaTeX 语法错误仍需打开题目核对；完整语法检查结果也不能代替数学内容核对。
    </p>

    <QuestionDetail v-model="detailVisible" :question-id="detailQuestionId" @edit="onEdit" />
  </div>
</template>

<script setup lang="ts">
import { inject, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import QuestionDetail from '@/components/QuestionDetail.vue'
import { auditFormulas, type FormulaIssue, type FormulaAuditSummary } from '@/api/formulaAudit'
import { useAppStore } from '@/stores/app'

const KIND_LABELS: Record<string, string> = {
  unclosed: '定界符没配对',
  empty: '空公式',
  braces: '花括号不配对',
  glued: '命令后粘连字母',
  delimiter: '伸缩括号无效',
}

const appStore = useAppStore()
// 与题库列表共用同一个编辑弹窗：体检发现问题后直接改，不跳页丢上下文
const openEditDialog = inject<(id: number | null) => void>('openEditDialog', () => {})
const loading = ref(false)
const items = ref<FormulaIssue[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const scanned = ref(false)
const onlyCurrentSubject = ref(false)
const filterType = ref<number | null>(null)
const filterKind = ref<string | null>(null)
const summary = ref<FormulaAuditSummary>({ scanned_questions: 0, formula_questions: 0,
  scanned_fields: 0, issue_count: 0, by_kind: {} })
let requestId = 0

async function run(targetPage = page.value) {
  const ticket = ++requestId
  page.value = targetPage
  loading.value = true
  try {
    const res = await auditFormulas({
      subject_id: onlyCurrentSubject.value ? appStore.currentSubjectId : null,
      type: filterType.value, kind: filterKind.value,
      page: page.value, page_size: pageSize.value,
    })
    if (ticket !== requestId) return
    const data = res.data.data
    summary.value = data.summary
    items.value = data.items
    total.value = data.total
    scanned.value = true
  } catch (error) {
    if (ticket === requestId) ElMessage.error(error instanceof Error ? error.message : '体检失败，请重试')
  } finally {
    if (ticket === requestId) loading.value = false
  }
}

const detailVisible = ref(false)
const detailQuestionId = ref<number | null>(null)
function openQuestion(id: number) {
  detailQuestionId.value = id
  detailVisible.value = true
}
function onEdit(id: number) {
  detailVisible.value = false
  openEditDialog(id)
}
onMounted(() => { void run(1) })
</script>

<style scoped>
.formula-audit { padding: 4px 0 40px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 14px; }
.page-head h2 { margin: 0 0 4px; font-size: var(--text-xl); }
.page-head .sub { margin: 0; color: var(--color-text-tertiary); font-size: var(--text-sm); max-width: 720px; }
.card { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-sm); }
.filter-card { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 12px 16px; margin-bottom: 12px; }
.filter-card .label { color: var(--color-text-tertiary); font-size: var(--text-sm); }
.filter-card .hint { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.filter-card .spacer { flex: 1 1 auto; }
.summary-row { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.stat { display: flex; flex-direction: column; align-items: center; justify-content: center; min-width: 104px; padding: 10px 14px; }
.stat .num { font-size: var(--text-xl); font-weight: 600; color: var(--color-text-primary); }
.stat .num.bad { color: var(--el-color-danger); }
.stat .cap { color: var(--color-text-tertiary); font-size: var(--text-xs); margin-top: 2px; }
.table-card { padding: 12px 16px; }
.snippet { font-family: var(--font-mono, ui-monospace, SFMono-Regular, Consolas, monospace); font-size: var(--text-xs);
  color: var(--color-text-secondary); overflow-wrap: anywhere; }
.pager { display: flex; align-items: center; justify-content: space-between; margin-top: 10px; }
.pager .hint { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.clear { margin: 8px 0 0; color: var(--color-success, #16a34a); font-size: var(--text-sm); }
.limits { margin: 12px 0 0; color: var(--color-text-tertiary); font-size: var(--text-xs); }
</style>
