<template>
  <div class="paper-manage">
    <PageHeader title="试卷管理" subtitle="按需组卷、预览与导出；试卷可继续编辑和重排。" breadcrumb="题库 / 试卷">
      <template #actions>
        <el-button type="primary" @click="openCreate">新建试卷</el-button>
      </template>
    </PageHeader>

    <div class="paper-table">
    <el-table :data="papers" v-loading="loading" style="width: 100%">
      <el-table-column prop="id" label="#" width="60" />
      <el-table-column prop="title" label="标题" min-width="200" />
      <el-table-column label="题目数" width="80">
        <template #default="{ row }">{{ row.question_count }}</template>
      </el-table-column>
      <el-table-column label="总分" width="70">
        <template #default="{ row }">{{ row.total_score }}</template>
      </el-table-column>
      <el-table-column label="时间" width="80">
        <template #default="{ row }">{{ row.time_limit_minutes ? row.time_limit_minutes + '分钟' : '不限' }}</template>
      </el-table-column>
      <el-table-column prop="updated_at" label="更新" width="160">
        <template #default="{ row }">{{ formatDateTime(row.updated_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="200" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEdit(row.id)">编辑</el-button>
          <el-button size="small" type="success" @click="openExport(row)">导出</el-button>
          <el-button size="small" type="danger" @click="doDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    </div>

    <div class="pagination-bar">
      <span>共 {{ total }} 份试卷</span>
      <el-pagination v-model:current-page="page" :page-size="pageSize" :total="total"
        layout="prev, pager, next" @current-change="loadPapers" />
    </div>

    <PaperExportDialog v-model="exportVisible" :paper-id="exportPaperId" :paper-title="exportPaperTitle" />
  </div>
</template>

<script setup lang="ts">
import { formatDateTime } from '@/utils/dateTime'
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { getPapers, deletePaper, type PaperItem } from '@/api/papers'
import PaperExportDialog from '@/components/PaperExportDialog.vue'
import PageHeader from '@/components/PageHeader.vue'

const router = useRouter()
const papers = ref<PaperItem[]>([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

const exportVisible = ref(false)
const exportPaperId = ref<number | null>(null)
const exportPaperTitle = ref('')

onMounted(() => loadPapers())

async function loadPapers() {
  loading.value = true
  try {
    const res = await getPapers(page.value, pageSize.value)
    const data = res.data.data
    papers.value = data?.items || []
    total.value = data?.total || 0
  } catch { /* handled */ } finally { loading.value = false }
}

function openCreate() {
  void router.push('/papers/new')
}

function openEdit(id: number) {
  void router.push('/papers/' + id + '/edit')
}

function openExport(row: PaperItem) {
  exportPaperId.value = row.id
  exportPaperTitle.value = row.title
  exportVisible.value = true
}

async function doDelete(row: PaperItem) {
  try {
    await ElMessageBox.confirm('确定删除？', '确认', { type: 'warning' })
    await deletePaper(row.id, row.version)
    ElMessage.success('已删除')
    loadPapers()
  } catch (error) {
    if (error !== 'cancel' && error !== 'close') await loadPapers()
  }
}
</script>

<style scoped>
.paper-manage { max-width: 1600px; margin: 0 auto; padding: 0; }
.paper-table { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-sm); padding: 4px 12px; }
.paper-table :deep(.el-table__header th) { background: var(--color-bg-base); color: var(--color-text-tertiary); font-size: var(--text-xs); font-weight: 600; }
.paper-table :deep(.el-table td.el-table__cell) { padding: 13px 0; }
.pagination-bar { display: flex; justify-content: space-between; align-items: center; margin-top: 14px; padding: 0 4px; font-size: var(--text-sm); color: var(--color-text-secondary); }
</style>