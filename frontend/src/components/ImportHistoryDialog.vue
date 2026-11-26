<template>
  <el-dialog v-model="dialogVisible" title="导入记录" width="1150px" style="max-width: 95vw">
    <p>最近 50 条。展开记录查看来源摘要与错误清单；历史未知信息显示“未记录”。</p>
    <p v-if="loading" role="status">正在加载导入记录…</p>
    <div v-else-if="loadError" role="alert">
      <p>导入记录加载失败，请重试。</p>
      <el-button @click="loadHistory">重试</el-button>
    </div>
    <el-table v-else :data="histories" max-height="400" row-key="id" :expand-row-keys="expandedIds.map(String)">
      <el-table-column type="expand" width="1" class-name="audit-expander">
        <template #default="{ row }">
          <div class="audit-details">
            <p>来源：{{ sourceLabel(row.source_kind) }}</p>
            <p>SHA-256：<code>{{ row.source_digest || '未记录' }}</code></p>
            <p>备份 ID：{{ row.backup_id ?? '未记录' }}</p>
            <p v-if="row.errors === null">错误清单：未记录</p>
            <p v-else-if="!row.errors.length">错误清单：无</p>
            <ul v-else>
              <li v-for="(error, index) in row.errors" :key="index">第 {{ error.row }} 行：{{ error.reason }}</li>
            </ul>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="明细" width="100">
        <template #default="{ row }">
          <el-button text @click="toggleDetails(row.id)" :aria-expanded="expandedIds.includes(row.id)">
            {{ expandedIds.includes(row.id) ? '收起明细' : '查看明细' }}
          </el-button>
        </template>
      </el-table-column>
      <el-table-column prop="id" label="ID" width="60" />
      <el-table-column prop="filename" label="文件名" min-width="180" />
      <el-table-column prop="format" label="格式" width="80" />
      <el-table-column label="操作者 ID" width="100">
        <template #default="{ row }">{{ row.owner_id ?? '未记录' }}</template>
      </el-table-column>
      <el-table-column label="总数" width="80">
        <template #default="{ row }">{{ row.total_count }}</template>
      </el-table-column>
      <el-table-column label="成功" width="80">
        <template #default="{ row }">
          <span style="color: var(--color-success)">{{ row.success_count }}</span>
        </template>
      </el-table-column>
      <el-table-column label="失败" width="80">
        <template #default="{ row }">
          <span style="color: var(--color-danger)">{{ row.fail_count }}</span>
        </template>
      </el-table-column>
      <el-table-column label="重复跳过" width="100">
        <template #default="{ row }">{{ row.duplicates_skipped ?? '未记录' }}</template>
      </el-table-column>
      <el-table-column prop="created_at" label="时间" width="170" />
    </el-table>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { getImportHistory, type ImportHistoryItem } from '@/api/imports'
import { parseImportHistoryResponse } from '@/api/importHistoryResponse'
import { createLatestRequest } from '@/utils/latestRequest'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()

const dialogVisible = computed({
  get: () => props.visible,
  set: (value: boolean) => {
    if (!value) resetHistory()
    emit('update:visible', value)
  },
})
const histories = ref<ImportHistoryItem[]>([])
const expandedIds = ref<number[]>([])
const loading = ref(false)
const loadError = ref(false)
const request = createLatestRequest()

function resetHistory() {
  request.invalidate()
  histories.value = []
  expandedIds.value = []
  loading.value = false
  loadError.value = false
}

watch(() => props.visible, (visible) => {
  if (visible) void loadHistory()
  else resetHistory()
}, { immediate: true })
onBeforeUnmount(() => request.invalidate())

function toggleDetails(id: number) {
  expandedIds.value = expandedIds.value.includes(id)
    ? expandedIds.value.filter(value => value !== id) : [...expandedIds.value, id]
}

async function loadHistory() {
  if (!props.visible) return
  const current = request.begin()
  histories.value = []
  expandedIds.value = []
  loadError.value = false
  loading.value = true
  try {
    const res = await getImportHistory(current.signal, current.isCurrent)
    if (current.isCurrent()) histories.value = parseImportHistoryResponse(res.data)
  } catch {
    if (current.isCurrent()) loadError.value = true
  } finally {
    if (current.isCurrent()) loading.value = false
  }
}

function sourceLabel(kind: ImportHistoryItem['source_kind']) {
  const labels: Record<string, string> = { file: '原始文件', text: '原始文本', manual: '手工请求', draft_snapshot: '历史草稿快照', exchange: '题库包' }
  return labels[kind || ''] || '未记录'
}
</script>

<style scoped>
.audit-details { padding: 4px 24px; overflow-wrap: anywhere; }
:deep(.audit-expander .cell) { display: none; }
</style>
