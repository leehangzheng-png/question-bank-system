<template>
  <el-dialog v-model="dialogVisible" title="导出题目" width="min(720px, calc(100vw - 32px))" :close-on-click-modal="false" :show-close="false">
    <el-form label-width="100px">
      <el-form-item label="导出格式">
        <el-radio-group v-model="format">
          <el-radio value="xlsx">Excel (.xlsx)</el-radio>
          <el-radio value="csv">CSV (.csv)</el-radio>
          <el-radio value="json">JSON (.json)</el-radio>
          <el-radio value="qbank">题库包 (.qbank)</el-radio>
          <el-radio value="docx">Word (.docx)</el-radio>
          <el-radio value="pdf">PDF (.pdf)</el-radio>
          <el-radio value="pptx">PPT 课件 (.pptx)</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-form-item label="导出范围">
        <el-radio-group v-model="scope">
          <el-radio value="all">全部题目</el-radio>
          <el-radio value="filtered">当前筛选结果</el-radio>
          <el-radio value="selected">手动勾选</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-form-item v-if="format === 'pdf' || format === 'pptx'" label="水印">
        <el-checkbox v-model="watermark">添加水印（用户名+时间）</el-checkbox>
      </el-form-item>
      <el-form-item>
        <el-button @click="previewCount" :loading="counting">查询数量</el-button>
        <span v-if="count !== null" class="export-count">
          将导出 <strong>{{ count }}</strong> 道题目
        </span>
      </el-form-item>
    </el-form>
    <el-alert v-if="format === 'qbank'" title="题库包用于跨系统导入，包含图片、答案状态、科目层级和标签；最多30 MiB、10000题。" type="info" :closable="false" class="export-message" />
    <el-alert v-if="semanticIds !== undefined" title="当前筛选结果将导出本次语义搜索返回的全部匹配题目（最多100题），包含其他分页；按题目ID排序，内容以导出执行时为准。" type="info" :closable="false" class="export-message" />
    <el-alert v-if="message" :title="message" type="error" :closable="false" show-icon class="export-message" />
    <section v-if="task" class="export-task" aria-label="当前导出任务">
      <div class="task-heading"><strong>{{ statusText(task.status) }}</strong><span>{{ task.format.toUpperCase() }} · {{ task.total_count }} 道题目</span></div>
      <div class="task-id">任务 <span data-testid="export-task-id">{{ task.id }}</span></div>
      <p v-if="task.status === 'queued'">等待前面的任务完成。关闭窗口后仍会继续排队。</p>
      <p v-else-if="task.status === 'cancelling'">已请求取消，正在等待执行进程退出。</p>
      <p v-else-if="task.status === 'running'">{{ phaseText(task.phase) }} · 已处理 {{ task.processed_count }} / {{ task.total_count }} 道题目</p>
      <p v-else-if="task.error_message">{{ task.error_message }}</p>
      <p v-else-if="task.status === 'succeeded'">文件已生成，可在有效期内下载。</p>
      <p v-else-if="task.status === 'expired'">导出文件已过期，请重新创建</p>
      <div class="task-actions">
        <el-button v-if="isActiveExport(task)" type="danger" plain :disabled="pending || task.status === 'cancelling'" @click="cancel()">取消任务</el-button>
        <el-button v-if="task.can_download" type="success" :loading="pending" @click="download()">下载文件</el-button>
        <el-button v-if="!isActiveExport(task)" :disabled="pending || !count" @click="doCreate">重新创建</el-button>
      </div>
    </section>
    <section class="recent-exports" aria-label="最近导出任务">
      <div class="task-heading"><strong>最近任务</strong><el-button text :disabled="pending" @click="restore">刷新状态</el-button></div>
      <p v-if="recentTasks.length === 0" class="empty-tasks">暂无导出任务</p>
      <ul v-else>
        <li v-for="item in recentTasks" :key="item.id">
          <span>{{ item.format.toUpperCase() }} · {{ item.total_count }} 题 · {{ statusText(item.status) }}</span>
          <div>
            <el-button text :disabled="pending" @click="selectTask(item)">查看任务</el-button>
            <el-button v-if="item.can_download" text type="success" :disabled="pending" @click="download(item.id)">下载</el-button>
          </div>
        </li>
      </ul>
    </section>
    <template #footer>
      <el-button @click="dialogVisible = false">关闭</el-button>
      <el-button type="primary" @click="doCreate" :loading="pending" :disabled="count === null || count === 0 || counting">
        {{ hasUnconfirmed ? '重试创建' : '创建任务' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch, onBeforeUnmount } from 'vue'
import { computed } from 'vue'
import { previewExportCount, buildExportSelection, type ExportSelection, type ExportFormat, type ExportScope, type ExportFilters, type ExportTaskStatus } from '@/api/exports'
import { useExportTask, isActiveExport, exportErrorMessage } from '@/composables/useExportTask'

const props = defineProps<{
  visible: boolean
  userId: number
  filters?: ExportFilters
  selectedIds?: number[]
  semanticIds?: number[] | null
}>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()

const dialogVisible = ref(props.visible)

const format = ref<ExportFormat>('xlsx')
const scope = ref<ExportScope>('all')
const watermark = ref(true)
const counting = ref(false)
const count = ref<number | null>(null)
const localError = ref('')
const { task, recentTasks, pending, error, hasUnconfirmed, create, restore, cancel, download, dispose, selectTask } = useExportTask(props.userId)
const message = computed(() => localError.value || error.value)
let previewVersion = 0
let previewedSelection: ExportSelection | null = null
function invalidatePreview() {
  previewVersion++
  previewedSelection = null
  count.value = null
  counting.value = false
  localError.value = ''
}
onBeforeUnmount(invalidatePreview)

watch(() => props.visible, (val) => {
  dialogVisible.value = val
  invalidatePreview()
  if (val) {
    if (props.semanticIds !== undefined) scope.value = 'filtered'
    restore()
  } else dispose()
}, { immediate: true })
watch(dialogVisible, (val) => {
  if (!val) dispose()
  emit('update:visible', val)
})
watch([scope, () => props.filters, () => props.selectedIds, () => props.semanticIds], invalidatePreview, { deep: true })

function statusText(status: ExportTaskStatus) {
  return { queued: '排队中', running: '执行中', cancelling: '正在取消', succeeded: '导出成功',
    failed: '导出失败', cancelled: '已取消', timed_out: '执行超时', expired: '已过期' }[status]
}
function phaseText(phase: string) {
  return ({ reading: '读取题目', rendering: '生成文件', finalizing: '校验文件' } as Record<string, string>)[phase] || '执行中'
}
async function previewCount() {
  const version = ++previewVersion
  counting.value = true
  count.value = null
  previewedSelection = null
  localError.value = ''
  try {
    const selection = buildExportSelection(scope.value, props.filters, props.selectedIds, props.semanticIds)
    const response = await previewExportCount(selection)
    if (version !== previewVersion) return
    count.value = response.data.data.count
    previewedSelection = selection
  } catch (cause) {
    if (version === previewVersion) localError.value = exportErrorMessage(cause)
  } finally {
    if (version === previewVersion) counting.value = false
  }
}

async function doCreate() {
  localError.value = ''
  try {
    if (!count.value || !previewedSelection || pending.value || counting.value) return
    await create({ format: format.value, selection: previewedSelection, watermark: watermark.value })
  } catch (cause) { localError.value = exportErrorMessage(cause) }
}
</script>

<style scoped>
.export-count { margin-left: 12px; }
.export-message { margin-bottom: 16px; }
.export-task { padding: 16px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-bg-base); }
.task-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.task-id { margin-top: 10px; font-size: var(--text-sm); color: var(--color-text-secondary); overflow-wrap: anywhere; }
.task-actions { display: flex; gap: 8px; }
.recent-exports { margin-top: 20px; }
.recent-exports ul { list-style: none; padding: 0; margin: 8px 0 0; max-height: 180px; overflow-y: auto; }
.recent-exports li { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px solid var(--color-border); }
.empty-tasks { color: var(--color-text-secondary); }
</style>
