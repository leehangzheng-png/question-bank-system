<template>
  <el-dialog :model-value="modelValue" title="科目管理" width="520px" data-testid="subject-manage"
    :close-on-click-modal="false" @update:model-value="onVisibleChange">
    <p class="hint">新增学科（例如「物理」）后，可以继续在它下面加章节；建题、导入、筛选都能选到这些节点。</p>

    <div class="add-root">
      <el-input v-model="rootName" placeholder="新学科名称，例如：物理" maxlength="40" clearable
        data-testid="root-subject-name" @keyup.enter="addRoot" />
      <el-button type="primary" :loading="busy" data-testid="add-root-subject" @click="addRoot">新增学科</el-button>
    </div>

    <el-tree :key="treeVersion" :data="tree" node-key="id" :props="{ children: 'children', label: 'name' }"
      default-expand-all :expand-on-click-node="false" empty-text="还没有科目" class="manage-tree">
      <template #default="{ data }">
        <span class="node">
          <span class="nm">{{ data.name }}<span v-if="data.question_count" class="cnt">({{ data.question_count }})</span></span>
          <span class="ops">
            <button type="button" :data-testid="'add-child-' + data.id" @click.stop="addChild(data)">＋章节</button>
            <button type="button" :data-testid="'rename-' + data.id" @click.stop="rename(data)">改名</button>
            <button type="button" :data-testid="'remove-' + data.id" @click.stop="remove(data)">删除</button>
          </span>
        </span>
      </template>
    </el-tree>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createSubject, deleteSubject, getSubjects, updateSubject, type SubjectItem } from '@/api/subjects'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

const tree = ref<SubjectItem[]>([])
// 每次重新拉数据都换 key：el-tree 的数据被整体替换后不会自动按 default-expand-all 展开，
// 不重挂载的话新加的章节会藏在收起的父节点里，看不见也点不到。
const treeVersion = ref(0)
const rootName = ref('')
const busy = ref(false)

function onVisibleChange(value: boolean) { emit('update:modelValue', value) }

function buildTree(flat: SubjectItem[]): SubjectItem[] {
  const byId = new Map<number, SubjectItem>()
  for (const item of flat) byId.set(item.id, { ...item, children: [] })
  const roots: SubjectItem[] = []
  for (const item of byId.values()) {
    const parent = item.parent_id === null ? undefined : byId.get(item.parent_id)
    if (parent) parent.children!.push(item)
    else roots.push(item)
  }
  const sort = (nodes: SubjectItem[]) => {
    nodes.sort((a, b) => (a.sort ?? 0) - (b.sort ?? 0) || a.id - b.id)
    nodes.forEach(node => sort(node.children || []))
  }
  sort(roots)
  return roots
}

async function load() {
  try {
    const res = await getSubjects()
    tree.value = buildTree(res.data.data || [])
    treeVersion.value += 1
  } catch { /* 拦截器已提示 */ }
}

watch(() => props.modelValue, visible => { if (visible) void load() })

function cleanName(value: string) { return (value || '').trim() }

async function addRoot() {
  const name = cleanName(rootName.value)
  if (!name) { ElMessage.warning('请填写学科名称'); return }
  busy.value = true
  try {
    await createSubject({ name, parent_id: null })
    rootName.value = ''
    await load()
    ElMessage.success('已新增学科「' + name + '」')
  } catch { /* 拦截器已提示 */ } finally { busy.value = false }
}

async function addChild(node: SubjectItem) {
  let value: string
  try {
    ({ value } = await ElMessageBox.prompt('在「' + node.name + '」下新增子科目（章节）', '新增子科目', {
      confirmButtonText: '新增', cancelButtonText: '取消', inputPlaceholder: '例如：力学', inputValue: '',
      inputValidator: (text: string) => (cleanName(text) ? true : '请填写子科目名称'),
    }))
  } catch { return }
  busy.value = true
  try {
    await createSubject({ name: cleanName(value), parent_id: node.id })
    await load()
    ElMessage.success('已新增「' + cleanName(value) + '」')
  } catch { /* 拦截器已提示 */ } finally { busy.value = false }
}

async function rename(node: SubjectItem) {
  let value: string
  try {
    ({ value } = await ElMessageBox.prompt('修改科目名称', '改名', {
      confirmButtonText: '保存', cancelButtonText: '取消', inputValue: node.name,
      inputValidator: (text: string) => (cleanName(text) ? true : '请填写科目名称'),
    }))
  } catch { return }
  if (cleanName(value) === node.name) return
  busy.value = true
  try {
    await updateSubject(node.id, { name: cleanName(value) })
    await load()
    ElMessage.success('已改名')
  } catch { /* 拦截器已提示 */ } finally { busy.value = false }
}

async function remove(node: SubjectItem) {
  try {
    await ElMessageBox.confirm('删除「' + node.name + '」？它下面的子科目会提升为顶层，题目不会被删除。',
      '删除科目', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  busy.value = true
  try {
    await deleteSubject(node.id)
    await load()
    ElMessage.success('已删除')
  } catch {
    // 有题目的科目后端返回 409，拦截器已把中文原因弹出来；这里只需把树刷回真实状态。
    await load()
  } finally { busy.value = false }
}
</script>

<style scoped>
.hint { margin: 0 0 8px; font-size: var(--text-sm); color: var(--color-text-tertiary); line-height: 1.6; }
.add-root { display: flex; gap: 8px; margin-bottom: 10px; }
.manage-tree { max-height: 46vh; overflow: auto; border: 1px solid var(--color-border-light);
  border-radius: 8px; padding: 6px; }
.node { display: flex; align-items: center; gap: 8px; width: 100%; }
.node .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.node .cnt { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.node .ops { display: flex; gap: 6px; }
.node .ops button { border: 0; background: transparent; color: var(--color-primary); font-size: var(--text-sm);
  cursor: pointer; padding: 0 2px; }
.node .ops button:nth-child(3) { color: var(--color-danger); }
</style>
