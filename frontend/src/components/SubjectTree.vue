<template>
  <div class="subject-tree">
    <!-- 搜索：32 个章一次铺开时靠滚动找，这里按名字过滤 -->
    <el-input v-model="keyword" size="small" clearable placeholder="搜索科目 / 章"
      class="tree-search" @input="applyFilter" />

    <div class="tree-actions">
      <button type="button" class="tree-link" :class="{ active: selectedId === null }"
        data-testid="all-questions" @click="selectAll">全部题目 ({{ totalCount }})</button>
      <span class="tree-spacer"></span>
      <button type="button" class="tree-link" data-testid="expand-tree" @click="expandAll">展开</button>
      <button type="button" class="tree-link" data-testid="collapse-tree" @click="collapseAll">折叠</button>
    </div>

    <!-- 新增学科/章节的入口：单独一行，不跟筛选按钮挤在一起（只在题库页给管理员看） -->
    <button v-if="isBankAdmin() && !standalone" type="button" class="tree-manage" data-testid="manage-subjects"
      @click="manageVisible = true">＋ 新增学科 / 章节</button>

    <!-- 默认只展开到年级层（Q3A）：32 个章不再一次铺开 -->
    <el-tree
      :key="treeKey"
      ref="treeRef"
      :data="treeData"
      :props="{ children: 'children', label: 'name' }"
      node-key="id"
      :default-expanded-keys="expandedKeys"
      highlight-current
      :expand-on-click-node="true"
      :filter-node-method="filterNode"
      @node-click="onNodeClick"
      :draggable="isBankAdmin() && !standalone"
      @node-drop="onNodeDrop"
      :allow-drop="allowDrop"
      :allow-drag="allowDrag"
    >
      <template #default="{ node, data }">
        <span class="el-tree-node__label">
          <span class="subject-name" :title="data.name">{{ data.name }}</span>
          <span class="subject-count" v-if="subtreeCount(data)">({{ subtreeCount(data) }})</span>
        </span>
      </template>
    </el-tree>

    <SubjectManageDialog v-if="!standalone" v-model="manageVisible" />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { isBankAdmin } from '@/utils/bankPermissions'
import SubjectManageDialog from '@/components/SubjectManageDialog.vue'
import { getSubjectTree, moveSubject, type SubjectItem } from '@/api/subjects'
import { useAppStore } from '@/stores/app'
import { createLatestRequest } from '@/utils/latestRequest'
import { onMetadataChange } from '@/utils/metadataChanges'

const props = defineProps<{
  refreshKey?: number
  /** 受控选中：传入时由父组件持有选中科目，本组件不写全局筛选状态 */
  modelValue?: number | null
  /** 独立模式：用于组卷等页面，点树只影响本页，不污染题库主页的筛选 */
  standalone?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: number | null] }>()
const selectedId = computed(() => (props.standalone ? (props.modelValue ?? null) : appStore.currentSubjectId))
const appStore = useAppStore()
const keyword = ref('')
const treeRef = ref()
const treeKey = ref(0)
// 默认展开键 = 顶层（数学）；点「展开」才铺到章，点「折叠」收回顶层
const expandedKeys = ref<number[]>([])
/** 树上显示的是**子树**题数：筛选本身按子树生效（subtree_ids），显示直接数会自相矛盾。 */
function subtreeCount(node: SubjectItem): number {
  return (node.question_count || 0) + (node.children || []).reduce((sum, child) => sum + subtreeCount(child), 0)
}
const totalCount = computed(() => treeData.value.reduce((sum, node) => sum + subtreeCount(node), 0))

function applyFilter(value: string) {
  treeRef.value?.filter(value)
}

function filterNode(value: string, data: any) {
  if (!value) return true
  return String(data.name).toLowerCase().includes(value.toLowerCase())
}

function collectIds(nodes: SubjectItem[]): number[] {
  return nodes.flatMap(node => [node.id, ...collectIds(node.children || [])])
}

function expandAll() {
  expandedKeys.value = collectIds(treeData.value)
  treeKey.value++
}

function collapseAll() {
  expandedKeys.value = treeData.value.map(node => node.id)
  treeKey.value++
}
const manageVisible = ref(false)
const treeData = ref<SubjectItem[]>([])
const reads = createLatestRequest()
const stopMetadata = onMetadataChange(change => {
  if (change.deletedSubjectId === selectedId.value) {
    if (props.standalone) emit('update:modelValue', null)
    else appStore.setSubject(null, '全部')
  }
  if (change.subjects) void loadTree()
})
watch(() => props.refreshKey, () => { void loadTree() })
onBeforeUnmount(() => { stopMetadata(); reads.invalidate() })

onMounted(async () => {
  await loadTree()
})

async function loadTree() {
  const request = reads.begin()
  try {
    const res = await getSubjectTree(request.signal, request.isCurrent)
    if (!request.isCurrent()) return
    treeData.value = res.data.data || []
    expandedKeys.value = treeData.value.map(node => node.id)
    treeKey.value++
    const findSelected = (nodes: SubjectItem[]): SubjectItem | undefined => {
      for (const node of nodes) {
        if (node.id === selectedId.value) return node
        const child = findSelected(node.children || [])
        if (child) return child
      }
    }
    const selected = findSelected(treeData.value)
    if (selected && !props.standalone) appStore.currentSubjectName = selected.name
  } catch {
    // error handled by interceptor
  }
}

function onNodeClick(data: SubjectItem) {
  if (props.standalone) { emit('update:modelValue', data.id); return }
  appStore.setSubject(data.id, data.name)
}

// Root "全部" click
function selectAll() {
  if (props.standalone) { emit('update:modelValue', null); return }
  appStore.setSubject(null, '全部')
}

function allowDrag(node: any) {
  return isBankAdmin()
}

function allowDrop(draggingNode: any, dropNode: any, type: string) {
  // Prevent dropping on itself or its children
  return isBankAdmin() && draggingNode.data.id !== dropNode.data.id
}

async function onNodeDrop(draggingNode: any, dropNode: any, dropType: string) {
  if (!isBankAdmin()) return
  const dragId = draggingNode.data.id
  let parentId: number | null = null
  let sort = 0

  if (dropType === 'inner') {
    parentId = dropNode.data.id
    sort = (dropNode.data.children || []).length
  } else {
    parentId = dropNode.data.parent_id || null
    // Find position among siblings
    const parent = dropNode.parent
    if (parent) {
      const siblings = parent.data.children || parent.data
      sort = siblings.findIndex((s: SubjectItem) => s.id === dragId)
    }
  }

  try {
    await moveSubject(dragId, { parent_id: parentId, sort })
  } catch {
    ElMessage.error('移动失败')
    await loadTree() // Reload to restore
  }
}
</script>

<style scoped>
.subject-tree {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tree-search { margin-bottom: 2px; }

.tree-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 2px 4px;
  border-bottom: 1px solid var(--color-border-light);
}

.tree-spacer { flex: 1; }

.tree-manage { width: 100%; border: 1px dashed var(--color-border); border-radius: 6px;
  background: transparent; color: var(--color-primary); font-size: var(--text-sm); padding: 4px 8px;
  cursor: pointer; margin-bottom: 2px; }
.tree-manage:hover { border-color: var(--color-primary); background: var(--color-primary-light); }

.tree-link {
  border: 0;
  background: transparent;
  color: var(--color-text-tertiary);
  font-size: var(--text-sm);
  cursor: pointer;
  padding: 1px 2px;
  border-radius: 4px;
}

.tree-link:hover { color: var(--color-primary); }

.tree-link.active {
  color: var(--color-primary-hover);
  font-weight: 600;
}

.subject-count {
  flex: 0 0 auto;
  color: var(--color-text-tertiary);
  font-size: var(--text-xs);
  margin-left: 4px;
  white-space: nowrap;
}

.subject-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:deep(.el-tree-node__label) {
  display: flex;
  align-items: center;
  width: 100%;
  min-width: 0;
}
</style>
