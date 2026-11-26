<template>
  <div class="batch-page">
    <PageHeader
      title="批量导入批次"
      subtitle="每份文件仍走文档导入的预览与确认链路；创建批次不会自动开跑，某份被拒绝不会中断整批。"
      breadcrumb="题库 / 批量导入"
    />
    <p v-if="!admin" class="hint">当前账号不是管理员，只能查看批次台账，不能创建、执行或取消。</p>

    <section class="card">
      <h3>新建批次</h3>
      <el-form :inline="false" label-width="136px" :disabled="submitting">
        <el-form-item label="语料目录">
          <el-input v-model="form.corpus_root" placeholder="例如 E:\学科题目\数学专题" />
        </el-form-item>
        <el-form-item label="匹配模式">
          <el-input v-model="patternsText" placeholder="*.docx,*.pdf" />
        </el-form-item>
        <el-form-item label="来源版本策略">
          <el-select v-model="form.source_version_policy" style="width: 260px">
            <el-option label="只入解析版（analysis_only）" value="analysis_only" />
            <el-option label="只入原卷版（paper_only）" value="paper_only" />
          </el-select>
          <span class="hint">pair_merge（解析版与原卷版合并）尚未实现：合并没做之前启用它会让同一道题各入一次，创建时会被拒绝。</span>
        </el-form-item>
        <el-form-item label="导入科目">
          <el-select v-model="form.subject_id" style="width: 260px" placeholder="选择科目">
            <el-option v-for="item in subjects" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="机器预核验">
          <el-switch v-model="form.auto_review" />
          <span class="hint">开：草稿行按与人工审核完全同一道校验自动标记已核验，标记人记为 batch:&lt;批次id&gt;；关：整件转 review_required，留给人工。</span>
        </el-form-item>
        <el-form-item>
          <el-button v-if="admin" type="primary" :loading="submitting" @click="createBatch">创建批次</el-button>
          <el-button @click="newRequestId">换一次请求编号</el-button>
          <span class="hint">请求编号：{{ form.request_id }}（同编号同参数重复提交返回同一批次；改了参数会被拒绝）</span>
        </el-form-item>
      </el-form>
      <p v-if="createError" role="alert">{{ createError }}</p>
    </section>

    <section class="card">
      <h3>
        批次台账
        <el-button size="small" @click="loadBatches">刷新列表</el-button>
      </h3>
      <p v-if="listLoading" role="status">正在加载批次列表…</p>
      <p v-else-if="listError" role="alert">{{ listError }}<el-button size="small" @click="loadBatches">重试</el-button></p>
      <el-table v-else :data="batches" max-height="260">
        <el-table-column prop="batch_id" label="批次 ID" width="230">
          <template #default="{ row }"><code>{{ row.batch_id }}</code></template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column prop="total_items" label="件数" width="80" />
        <el-table-column label="成功/跳过/失败" width="140">
          <template #default="{ row }">{{ row.succeeded }} / {{ row.skipped }} / {{ row.failed }}</template>
        </el-table-column>
        <el-table-column prop="corpus_root" label="目录" min-width="200" />
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button size="small" text @click="select(row.batch_id)">查看台账</el-button>
          </template>
        </el-table-column>
        <template #empty>还没有批次。上面创建一个（创建本身不会开跑）。</template>
      </el-table>
    </section>

    <section v-if="detail" class="card">
      <h3>
        批次 {{ detail.batch_id }}
        <el-button size="small" :loading="detailLoading" @click="loadDetail(detail.batch_id)">刷新进度</el-button>
        <el-button v-if="admin" type="primary" size="small" :disabled="!detail.can_resume" @click="resume">
          {{ detail.status === 'cancelling' ? '撤销取消并继续' : '开始执行' }}
        </el-button>
        <el-button v-if="admin" type="warning" size="small"
                   :disabled="!['queued', 'running', 'cancelling'].includes(detail.status)" @click="cancel">
          暂停（跑完当前这份停止）
        </el-button>
      </h3>
      <p v-if="maintenance" role="status">{{ maintenance }}</p>
      <p v-if="actionError" role="alert">{{ actionError }}</p>
      <p v-if="!detail.can_resume && detail.lease_until" class="hint">
        租约要到 {{ formatTime(detail.lease_until) }} 才到期，到期后才能续跑（强杀或取消后这是正常等待）。
      </p>

      <div class="columns">
        <div class="column ok"><span class="num">{{ detail.succeeded }}</span><span class="label">成功入库</span></div>
        <div class="column skip"><span class="num">{{ detail.skipped }}</span><span class="label">跳过并记原因</span></div>
        <div class="column bad"><span class="num">{{ detail.failed }}</span><span class="label">失败</span></div>
        <div class="column"><span class="num">{{ detail.pending }}</span><span class="label">未跑</span></div>
      </div>
      <p>
        题数：预览 {{ detail.questions_expected }} · 入库 {{ detail.questions_imported }} ·
        逐行跳过 {{ detail.questions_skipped }}
        <template v-if="detail.marker_mismatch"> · 题号标记数与切块数不一致 {{ detail.marker_mismatch }} 件</template>
      </p>
      <p v-if="skipCodeText">{{ skipCodeText }}</p>
      <p class="hint">
        策略 {{ detail.source_version_policy }} · 机器预核验 {{ detail.auto_review ? '开' : '关' }} ·
        去重 {{ detail.dedup_scope }}/{{ detail.duplicate_policy }} ·
        预算快照 {{ budgetText }}
      </p>

      <el-form :inline="true" class="filters">
        <el-form-item label="只看">
          <el-select v-model="itemFilter" style="width: 160px" @change="loadItems">
            <el-option label="全部" value="" />
            <el-option label="成功入库" value="imported" />
            <el-option label="跳过" value="skipped" />
            <el-option label="失败" value="failed" />
            <el-option label="未跑" value="pending" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-table :data="items" max-height="420">
        <el-table-column prop="ordinal" label="#" width="60" />
        <el-table-column prop="rel_path" label="文件" min-width="260" />
        <el-table-column prop="status" label="状态" width="100" />
        <el-table-column label="原因" width="150">
          <template #default="{ row }">
            <el-tooltip v-if="row.skip_code || row.error_code" :content="reasonOf(row)" placement="top">
              <code>{{ row.skip_code || row.error_code }}</code>
            </el-tooltip>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="题数（入库/预览）" width="150">
          <template #default="{ row }">{{ row.imported_questions }} / {{ row.preview_questions }}</template>
        </el-table-column>
        <el-table-column label="逐行" width="120">
          <template #default="{ row }">
            <el-tooltip v-if="Object.keys(row.row_skip_codes || {}).length"
                        :content="rowsOf(row)" placement="top">
              <span>{{ Object.keys(row.row_skip_codes).length }} 行被挡</span>
            </el-tooltip>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column label="备份点" width="90">
          <template #default="{ row }">{{ row.backup_id ?? '—' }}</template>
        </el-table-column>
        <template #empty>这个筛选条件下没有条目。</template>
      </el-table>
      <p class="hint">
        「逐行」列显示该行被哪条门禁挡下（缺选项 / 答案未知 / 审核未通过）；这些行不会入库，也不会静默丢弃。
        备份点列是该件写入之前的最近备份点编号，恢复到该点会丢掉同一备份点之后的件。
      </p>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import PageHeader from '@/components/PageHeader.vue'
import {
  cancelImportBatch, createImportBatch, getImportBatch, listImportBatchItems, listImportBatches,
  resumeImportBatch,
  type BatchItemRow, type BatchListItem, type BatchSummary,
} from '@/api/imports'
import { getSubjects } from '@/api/subjects'
import { isBankAdmin } from '@/utils/bankPermissions'

const admin = ref(false)
const subjects = ref<Array<{ id: number; name: string }>>([])
const batches = ref<BatchListItem[]>([])
const detail = ref<BatchSummary | null>(null)
const selectedId = ref()
const items = ref<BatchItemRow[]>([])
const itemFilter = ref('')
const submitting = ref(false)
const listLoading = ref(false)
const detailLoading = ref(false)
const listError = ref('')
const createError = ref('')
const actionError = ref('')
const maintenance = ref('')
let timer: number | undefined

const form = ref({
  corpus_root: 'E:\\学科题目\\数学专题',
  source_version_policy: 'analysis_only' as 'analysis_only' | 'paper_only',
  subject_id: 0,
  auto_review: true,
  request_id: '',
})
const patternsText = ref('*.docx,*.pdf')

const patterns = computed(() => patternsText.value.split(',').map(s => s.trim()).filter(Boolean))
const skipCodeText = computed(() => {
  const codes = detail.value?.by_skip_code || {}
  const parts = Object.entries(codes).sort((a, b) => b[1] - a[1])
  return parts.length ? `跳过原因分布：${parts.map(([code, n]) => `${code} ${n} 件`).join('、')}` : ''
})
const budgetText = computed(() => Object.entries(detail.value?.budget_snapshot || {})
  .map(([key, value]) => `${key}=${value}`).join('，') || '未记录')

function hexRequestId(): string {
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
}

function newRequestId() {
  form.value.request_id = hexRequestId()
}

function formatTime(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}

function reasonOf(row: BatchItemRow): string {
  const code = row.skip_code || row.error_code || ''
  const message = row.skip_reason || row.error_message || ''
  return `${code}${message ? `：${message}` : ''}`
}

function rowsOf(row: BatchItemRow): string {
  return Object.entries(row.row_skip_codes || {})
    .map(([index, code]) => `第 ${index} 题 ${code}`).join('；')
}

async function loadBatches() {
  listLoading.value = true
  listError.value = ''
  try {
    const response = await listImportBatches({ limit: 50 })
    batches.value = response.data.data.batches
  } catch (error) {
    listError.value = `批次列表加载失败：${(error as Error).message}`
  } finally {
    listLoading.value = false
  }
}

async function loadDetail(batchId: string) {
  detailLoading.value = true
  try {
    const response = await getImportBatch(batchId, undefined)
    detail.value = response.data.data
    maintenance.value = ''
  } catch (error) {
    // 备份点期间应用会进入维护模式，这是既有安全设计：保持轮询，不报成故障。
    const message = (error as Error).message || ''
    maintenance.value = message.includes('维护') || message.includes('backup')
      ? '正在打批次备份点（应用短暂无暇响应），稍后自动重试…'
      : `批次状态读取失败：${message}`
  } finally {
    detailLoading.value = false
  }
}

async function loadItems() {
  if (!detail.value) return
  const response = await listImportBatchItems(detail.value.batch_id,
    { status: itemFilter.value || undefined, limit: 500 })
  items.value = response.data.data.items
}

async function select(batchId: string) {
  selectedId.value = batchId
  await loadDetail(batchId)
  await loadItems()
  schedulePoll()
}

async function refreshSelected() {
  if (!selectedId.value) return
  await loadDetail(selectedId.value)
  if (detail.value) await loadItems()
}

function schedulePoll() {
  window.clearTimeout(timer)
  if (!selectedId.value) return
  // 只在批次还可能推进时轮询；已结束就停，避免无意义地压着应用。
  if (detail.value && !['queued', 'running', 'cancelling'].includes(detail.value.status)) return
  timer = window.setTimeout(async () => {
    await refreshSelected()
    schedulePoll()
  }, 5000)
}

async function createBatch() {
  submitting.value = true
  createError.value = ''
  try {
    const response = await createImportBatch({
      corpus_root: form.value.corpus_root,
      patterns: patterns.value,
      source_version_policy: form.value.source_version_policy,
      dedup_scope: 'global',
      duplicate_policy: 'skip',
      subject_id: form.value.subject_id,
      tag_ids: [],
      request_id: form.value.request_id,
      auto_review: form.value.auto_review,
    })
    detail.value = response.data.data
    selectedId.value = detail.value.batch_id
    await loadBatches()
    await loadItems()
    schedulePoll()
  } catch (error) {
    createError.value = (error as Error).message
  } finally {
    submitting.value = false
  }
}

async function resume() {
  if (!detail.value) return
  actionError.value = ''
  try {
    const response = await resumeImportBatch(detail.value.batch_id)
    detail.value = response.data.data
    await loadItems()
    schedulePoll()
  } catch (error) {
    actionError.value = (error as Error).message
  }
}

async function cancel() {
  if (!detail.value) return
  actionError.value = ''
  try {
    const response = await cancelImportBatch(detail.value.batch_id)
    detail.value = response.data.data
  } catch (error) {
    actionError.value = (error as Error).message
  }
}

onMounted(async () => {
  admin.value = isBankAdmin()
  newRequestId()
  try {
    const response = await getSubjects()
    subjects.value = response.data.data.map(item => ({ id: item.id, name: item.name }))
    form.value.subject_id = subjects.value[0]?.id ?? 0
  } catch {
    subjects.value = []
  }
  await loadBatches()
})

onBeforeUnmount(() => window.clearTimeout(timer))
</script>

<style scoped>
.batch-page { max-width: 1600px; margin: 0 auto; padding: 0 0 32px; }
.card { background: var(--el-bg-color, #fff); border: 1px solid var(--el-border-color-lighter, #eee);
  border-radius: 12px; padding: 16px 18px; margin-bottom: 14px; box-shadow: var(--shadow-sm); }
.card h3 { margin: 0 0 10px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.hint { color: var(--el-text-color-secondary, #666); font-size: var(--text-sm); margin: 4px 0; }
.columns { display: flex; gap: 12px; margin: 10px 0; }
.column { min-width: 120px; border-radius: 6px; padding: 8px 10px; border: 1px solid var(--el-border-color-lighter, #eee); }
.column .num { font-size: 20px; font-weight: 600; display: block; }
.column.ok { background: var(--el-color-success-light-9, #f0f9eb); }
.column.skip { background: var(--el-color-warning-light-9, #fdf6ec); }
.column.bad { background: var(--el-color-danger-light-9, #fef0f0); }
.filters { margin-top: 8px; }
</style>
