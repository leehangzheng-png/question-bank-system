<template>
  <el-dialog v-model="dialogVisible" title="标签管理" width="900px" @close="onClose">
    <el-tabs v-model="activeTab" @tab-change="onTabChange">
      <el-tab-pane label="标签列表" name="list">
        <div v-if="isBankAdmin()" style="margin-bottom: 12px">
          <el-input
            v-model="newTagName"
            placeholder="输入新标签名，回车添加"
            @keyup.enter="addTag"
            clearable
          >
            <template #append>
              <el-button @click="addTag">添加</el-button>
            </template>
          </el-input>
        </div>
        <el-table :data="tags" max-height="420">
          <el-table-column prop="name" label="标签名">
            <template #default="{ row }">
              <template v-if="isBankAdmin() && editingId === row.id">
                <el-input
                  v-model="editName"
                  size="small"
                  @keyup.enter="saveEdit(row.id)"
                  @blur="saveEdit(row.id)"
                />
              </template>
              <template v-else>
                <el-tag>{{ row.name }}</el-tag>
              </template>
            </template>
          </el-table-column>
          <el-table-column v-if="isBankAdmin()" label="操作" width="120">
            <template #default="{ row }">
              <el-button size="small" @click="startEdit(row)">编辑</el-button>
              <el-button size="small" type="danger" @click="removeTag(row.id)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane v-if="isBankAdmin()" label="疑似重复" name="candidates">
        <div class="cand-bar">
          <el-button size="small" :loading="loadingCandidates" data-testid="reload-candidates"
            @click="loadCandidates">重新扫描</el-button>
          <el-switch v-model="showIgnored" active-text="显示已忽略" />
          <span class="hint" data-testid="candidate-count">
            候选 {{ visibleCandidates.length }} 组；合并只在你点「合并」时发生，且可撤销。
          </span>
        </div>
        <el-table :data="visibleCandidates" max-height="420" empty-text="没有疑似重复的标签"
          data-testid="candidate-table">
          <el-table-column label="保留" min-width="230">
            <template #default="{ row }">
              <el-tag type="success" size="small" class="tag-name" :title="row.target.name">{{ row.target.name }}</el-tag>
              <span class="count">{{ row.target.count }} 题</span>
            </template>
          </el-table-column>
          <el-table-column label="合并掉" min-width="230">
            <template #default="{ row }">
              <el-tag size="small" class="tag-name" :title="row.source.name">{{ row.source.name }}</el-tag>
              <span class="count">{{ row.source.count }} 题</span>
            </template>
          </el-table-column>
          <el-table-column label="依据" width="140">
            <template #default="{ row }">
              <el-tag size="small" type="info">
                {{ row.reason === 'same_name' ? '去前缀后同名' : '相似度 ' + row.score }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="170">
            <template #default="{ row, $index }">
              <el-button size="small" type="primary" :loading="merging === $index" @click="merge(row)">合并</el-button>
              <el-button size="small" text @click="toggleIgnore(row)">
                {{ isIgnored(row) ? '取消忽略' : '忽略' }}
              </el-button>
            </template>
          </el-table-column>
        </el-table>
        <p class="note">合并会把「合并掉」标签下的题目并到「保留」标签，然后删掉「合并掉」标签；撤销时恢复该标签与它原来的题目，但不会把题目从「保留」标签里再摘掉。</p>
      </el-tab-pane>

      <el-tab-pane v-if="isBankAdmin()" label="合并记录" name="merges">
        <el-table :data="merges" max-height="420" empty-text="还没有合并记录" data-testid="merge-log-table">
          <el-table-column label="时间" width="170">
            <template #default="{ row }"><span class="nowrap">{{ formatTime(row.created_at) }}</span></template>
          </el-table-column>
          <el-table-column label="被合并 / 恢复范围" min-width="210">
            <template #default="{ row }">
              <div class="merge-source" :title="row.source_name">{{ row.source_name }}</div>
              <div v-if="row.restore_scope !== 'source_snapshot'" class="restore-warning">历史恢复信息不完整</div>
              <div v-else class="restore-count">合并前记录 {{ row.restore_count }} 题</div>
            </template>
          </el-table-column>
          <el-table-column label="合并到" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.target_name }}</template>
          </el-table-column>
          <el-table-column prop="moved_count" label="搬题数" width="80" />
          <el-table-column label="状态" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.undone_at ? 'info' : 'success'">
                {{ row.undone_at ? '已撤销' : '已生效' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" :disabled="Boolean(row.undone_at)" @click="undo(row)">撤销</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="merge-pager">
          <span aria-live="polite">第 {{ Math.floor(mergesOffset / MERGE_PAGE_SIZE) + 1 }} 页 · 每页 {{ MERGE_PAGE_SIZE }} 条</span>
          <el-button size="small" :disabled="loadingMerges || mergesOffset === 0"
            @click="loadMerges(mergesOffset - MERGE_PAGE_SIZE)">上一页</el-button>
          <el-button size="small" :disabled="loadingMerges || !hasMoreMerges"
            @click="loadMerges(mergesOffset + MERGE_PAGE_SIZE)">下一页</el-button>
        </div>
        <p class="note">历史恢复信息不完整的记录仅恢复已记录题目；原有重叠题目可能无法恢复，需依据合并前备份核对。已删除的题目不会恢复。</p>
      </el-tab-pane>
    </el-tabs>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { isBankAdmin } from '@/utils/bankPermissions'
import { formatDateTime } from '@/utils/dateTime'
import {
  getTags, createTag, updateTag, deleteTag, type TagItem,
  getMergeCandidates, mergeTags, getTagMerges, undoTagsMerge,
  type TagMergeCandidate, type TagMergeLog,
} from '@/api/tags'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()

const dialogVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

const activeTab = ref<'list' | 'candidates' | 'merges'>('list')
const tags = ref<TagItem[]>([])
const newTagName = ref('')
const editingId = ref<number | null>(null)
const editName = ref('')

const candidates = ref<TagMergeCandidate[]>([])
const loadingCandidates = ref(false)
const merging = ref<number | null>(null)
const showIgnored = ref(false)
const merges = ref<TagMergeLog[]>([])
const MERGE_PAGE_SIZE = 20
const mergesOffset = ref(0)
const hasMoreMerges = ref(false)
const loadingMerges = ref(false)
let mergesGeneration = 0

//: 「忽略」只在这个浏览器记住：它是个人的降噪开关，不是全库状态
const IGNORED_KEY = 'qbank:tag-merge-ignored:v1'
const ignored = ref<Set<string>>(readIgnored())

function readIgnored(): Set<string> {
  try {
    const raw = localStorage.getItem(IGNORED_KEY)
    const value: unknown = raw ? JSON.parse(raw) : []
    return new Set(Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])
  } catch { return new Set() }
}

function writeIgnored() {
  try { localStorage.setItem(IGNORED_KEY, JSON.stringify([...ignored.value])) } catch { /* 存不下时仅本页生效 */ }
}

const pairKey = (row: TagMergeCandidate) => row.source.name + '|' + row.target.name
const isIgnored = (row: TagMergeCandidate) => ignored.value.has(pairKey(row))
const visibleCandidates = computed(() => candidates.value.filter(row => showIgnored.value || !isIgnored(row)))

watch(() => props.visible, (val) => {
  if (!val) return
  activeTab.value = 'list'
  void loadTags()
})

function onTabChange(name: string | number) {
  if (name === 'candidates' && !candidates.value.length) void loadCandidates()
  if (name === 'merges') void loadMerges()
}

function onClose() {
  candidates.value = []
  merges.value = []
  mergesGeneration++
  mergesOffset.value = 0
  hasMoreMerges.value = false
  loadingMerges.value = false
}

async function loadTags() {
  try {
    const res = await getTags()
    tags.value = res.data.data || []
  } catch { /* handled */ }
}

async function addTag() {
  if (!isBankAdmin()) return
  if (!newTagName.value.trim()) return
  try {
    await createTag({ name: newTagName.value.trim() })
    newTagName.value = ''
    await loadTags()
    ElMessage.success('标签已添加')
  } catch { /* handled */ }
}

function startEdit(row: TagItem) {
  if (!isBankAdmin()) return
  editingId.value = row.id
  editName.value = row.name
}

async function saveEdit(id: number) {
  if (!isBankAdmin()) return
  if (!editName.value.trim()) {
    editingId.value = null
    return
  }
  try {
    await updateTag(id, { name: editName.value.trim() })
    editingId.value = null
    await loadTags()
  } catch { /* handled */ }
}

async function removeTag(id: number) {
  if (!isBankAdmin()) return
  try {
    await ElMessageBox.confirm('确定要删除这个标签吗？', '提示', { type: 'warning' })
    if (!isBankAdmin()) return
    await deleteTag(id)
    await loadTags()
    ElMessage.success('标签已删除')
  } catch { /* cancelled or error */ }
}

// ---------------------------------------------------------------
// 疑似重复 / 合并 / 撤销
// ---------------------------------------------------------------

async function loadCandidates() {
  if (!isBankAdmin()) return
  loadingCandidates.value = true
  try {
    const res = await getMergeCandidates()
    candidates.value = res.data.data || []
  } catch { /* handled */ } finally {
    loadingCandidates.value = false
  }
}

async function merge(row: TagMergeCandidate) {
  if (!isBankAdmin() || merging.value !== null) return
  try {
    await ElMessageBox.confirm(
      `把「${row.source.name}」下的 ${row.source.count} 道题并到「${row.target.name}」，然后删除「${row.source.name}」。合并后可在「合并记录」里撤销。`,
      '确认合并标签', { type: 'warning', confirmButtonText: '合并' })
  } catch { return }
  merging.value = candidates.value.indexOf(row)
  try {
    const res = await mergeTags({ source_id: row.source.id, target_id: row.target.id })
    ElMessage.success('已合并 ' + res.data.data.moved + ' 道题的标签')
    candidates.value = candidates.value.filter(item => item !== row)
    await Promise.all([loadTags(), loadMerges()])
  } catch { /* handled */ } finally {
    merging.value = null
  }
}

function toggleIgnore(row: TagMergeCandidate) {
  const key = pairKey(row)
  if (ignored.value.has(key)) ignored.value.delete(key)
  else ignored.value.add(key)
  ignored.value = new Set(ignored.value)
  writeIgnored()
}

async function loadMerges(offset = 0) {
  if (!isBankAdmin()) return
  const generation = ++mergesGeneration
  loadingMerges.value = true
  try {
    // 多取一条判断下一页，接口保持旧的列表响应结构。
    const res = await getTagMerges(MERGE_PAGE_SIZE + 1, offset)
    if (generation !== mergesGeneration) return
    const records = res.data.data || []
    merges.value = records.slice(0, MERGE_PAGE_SIZE)
    mergesOffset.value = offset
    hasMoreMerges.value = records.length > MERGE_PAGE_SIZE
  } catch { /* handled */ } finally {
    if (generation === mergesGeneration) loadingMerges.value = false
  }
}

async function undo(row: TagMergeLog) {
  if (!isBankAdmin()) return
  const complete = row.restore_scope === 'source_snapshot'
  const count = row.restore_count ?? row.moved_count
  const detail = complete
    ? `按合并前记录的 ${count} 道题恢复标签关联。`
    : `历史恢复信息不完整；仅恢复已记录的 ${count} 道题，原有重叠题目可能无法恢复，需依据合并前备份核对。`
  try {
    await ElMessageBox.confirm(`恢复标签「${row.source_name}」。${detail}已删除的题目不会恢复。`,
      '撤销合并', { type: 'warning', confirmButtonText: '撤销' })
  } catch { return }
  try {
    const res = await undoTagsMerge(row.id)
    const message = `已恢复标签「${res.data.data.name}」及 ${res.data.data.restored} 道题的关联`
    if ((res.data.data.log ?? row).restore_scope === 'source_snapshot') ElMessage.success(message)
    else ElMessage.warning(message + '；历史恢复信息不完整，仅恢复已记录题目')
    await Promise.all([loadMerges(mergesOffset.value), loadTags()])
  } catch { /* handled */ }
}

// 合并记录只看分钟：秒是噪音，还会把「时间」列挤成省略号
const formatTime = (value: string) => formatDateTime(value, { seconds: false })
</script>

<style scoped>
.nowrap { white-space: nowrap; }
.count { margin-left: 6px; color: var(--color-text-tertiary); font-size: var(--text-xs); white-space: nowrap; }
.tag-name { max-width: 190px; }
.tag-name :deep(.el-tag__content) { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cand-bar { display: flex; align-items: center; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.cand-bar .hint { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.note { margin: 10px 0 0; color: var(--color-text-tertiary); font-size: var(--text-xs); line-height: 1.6; }
.merge-pager { display: flex; align-items: center; justify-content: flex-end; gap: 12px; margin-top: 12px; }
.merge-pager span, .restore-count { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.merge-source { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.restore-warning { color: var(--el-color-warning-dark-2); font-size: var(--text-xs); }
</style>
