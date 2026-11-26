<template>
  <div class="favorites-page">
    <PageHeader
      title="我的收藏"
      subtitle="把题目收进自己的收藏夹，按夹分组、加备注、排序；后续可从收藏夹一键组卷/练习。"
      breadcrumb="题库 / 收藏"
    >
      <template #actions>
        <el-button type="primary" @click="openCreate">新建收藏夹</el-button>
      </template>
    </PageHeader>

    <div class="layout">
      <aside class="folder-pane">
        <div v-loading="foldersLoading">
          <!-- 用 div + role=button：操作按钮不能嵌套在 <button> 里（无效 HTML，点击行为不可靠） -->
          <div v-for="(folder, index) in folders" :key="folder.id" role="button" tabindex="0"
            :class="['folder-row', { active: folder.id === selectedId }]" @click="selectFolder(folder.id)"
            @keyup.enter="selectFolder(folder.id)">
            <span class="name" :title="folder.note || ''">{{ folder.name }}</span>
            <span class="count">{{ folder.items_count }}</span>
            <span class="ops" @click.stop>
              <button title="上移" :disabled="index === 0" @click="moveFolder(index, -1)">↑</button>
              <button title="下移" :disabled="index === folders.length - 1" @click="moveFolder(index, 1)">↓</button>
              <button title="改名/备注" @click="openEdit(folder)">✎</button>
              <button title="删除收藏夹" @click="removeFolder(folder)">✕</button>
            </span>
          </div>
          <p v-if="!folders.length && !foldersLoading" class="empty">还没有收藏夹，点右上角新建。</p>
        </div>
      </aside>

      <section class="item-pane">
        <div class="item-head">
          <div>
            <b>{{ activeFolder?.name || '收藏' }}</b>
            <span class="sub">{{ total }} 题{{ activeFolder?.note ? ' · ' + activeFolder.note : '' }}</span>
          </div>
          <div class="head-actions">
            <el-button size="small" :disabled="!activeFolder" @click="openShare">分享</el-button>
            <el-button size="small" :disabled="!items.length" @click="practiceFolder">练这个夹</el-button>
            <el-button size="small" type="primary" :disabled="!items.length" @click="composeFromFolder">用它组卷</el-button>
          </div>
        </div>

        <div v-loading="itemsLoading" class="item-list">
          <article v-for="(item, index) in items" :key="item.id"
            :class="['item-card', { dragging: dragIndex === index, dragover: dragOverIndex === index }]"
            :data-qid="item.question_id" draggable="true"
            @dragstart="onDragStart($event, index)" @dragover.prevent="onDragOver(index)"
            @dragleave="onDragLeave(index)" @drop.prevent="onDrop(index)" @dragend="clearDrag">
            <div class="item-meta">
              <span class="drag-handle" title="按住拖动排序">⠿</span>
              <el-tag size="small">{{ typeName(item.type) }}</el-tag>
              <span>难度 {{ item.difficulty }}</span>
              <span v-if="item.subject_name">{{ item.subject_name }}</span>
              <span class="sp" />
              <span class="seq">第 {{ (page - 1) * pageSize + index + 1 }} 题</span>
            </div>
            <div class="stem"><InlineQuestionText :text="item.content" :images="item.images || []" compact lazy /></div>
            <p v-if="item.note" class="note">备注：{{ item.note }}</p>
            <footer class="item-ops">
              <el-button size="small" :disabled="index === 0" @click="moveItem(index, -1)">上移</el-button>
              <el-button size="small" :disabled="index === items.length - 1" @click="moveItem(index, 1)">下移</el-button>
              <el-button size="small" @click="openItemNote(item)">备注</el-button>
              <el-button size="small" type="danger" plain @click="removeItem(item)">取消收藏</el-button>
            </footer>
          </article>
          <p v-if="!items.length && !itemsLoading" class="empty">
            这个收藏夹还是空的：在题库列表点 ☆ 把题目收进来。
          </p>
        </div>

        <el-pagination v-if="total > pageSize" class="pager" layout="prev, pager, next, sizes"
          :current-page="page" :page-size="pageSize" :page-sizes="[10, 20, 50]"
          :total="total" @current-change="onPage" @size-change="onSize" />
      </section>
    </div>

    <el-dialog v-model="folderDialog" :title="folderMode === 'create' ? '新建收藏夹' : '编辑收藏夹'" width="440px">
      <el-form label-width="72px">
        <el-form-item label="名称">
          <el-input v-model="folderForm.name" maxlength="50" placeholder="例如：易错题 / 期末复习" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="folderForm.note" type="textarea" :rows="3" maxlength="500" show-word-limit
            placeholder="这个收藏夹收什么题（可选）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="folderDialog = false">取消</el-button>
        <el-button type="primary" :loading="savingFolder" @click="saveFolder">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="shareDialog" title="分享收藏夹" width="520px">
      <div v-loading="shareLoading" class="share-body">
        <template v-if="shareInfo">
          <p class="share-label">链接（只读页面，答案默认隐藏，点开才显示）</p>
          <div class="share-link">
            <el-input :model-value="shareUrl" readonly />
            <el-button @click="copyShareLink">复制</el-button>
          </div>
          <p class="share-hint">
            {{ shareInfo.password_protected ? '已设置访问密码' : '无需密码' }} ·
            {{ shareInfo.expires_at ? '有效期至 ' + formatTime(shareInfo.expires_at) : '长期有效' }}
          </p>
        </template>
        <el-form label-width="88px" class="share-form">
          <el-form-item label="访问密码">
            <el-input v-model="sharePassword" show-password maxlength="50"
              :placeholder="shareInfo?.password_protected ? '留空则取消密码' : '留空则无需密码'" />
          </el-form-item>
          <el-form-item label="有效期">
            <el-select v-model="shareExpire" placeholder="长期有效" clearable style="width: 100%">
              <el-option label="1 小时" :value="1" />
              <el-option label="24 小时" :value="24" />
              <el-option label="7 天" :value="168" />
              <el-option label="30 天" :value="720" />
            </el-select>
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button v-if="shareInfo" type="danger" plain @click="revokeShare">撤销链接</el-button>
        <el-button @click="shareDialog = false">关闭</el-button>
        <el-button type="primary" :loading="shareSaving" @click="saveShare">
          {{ shareInfo ? '更新链接' : '生成链接' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="noteDialog" title="题目备注" width="440px">
      <el-input v-model="itemNote" type="textarea" :rows="3" maxlength="500" show-word-limit
        placeholder="记录这道题为什么收藏（可选）" />
      <template #footer>
        <el-button @click="noteDialog = false">取消</el-button>
        <el-button type="primary" :loading="savingNote" @click="saveItemNote">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { formatDateTime } from '@/utils/dateTime'
import { ElMessage, ElMessageBox } from 'element-plus'
import InlineQuestionText from '@/components/InlineQuestionText.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useFavoritesStore } from '@/stores/favorites'
import { isCurrentAuthIdentity, readAuthIdentity } from '@/utils/authSession'
import {
  createFavoriteFolder,
  createFolderShare,
  deleteFavoriteFolder,
  deleteFolderShare,
  getFavoriteItems,
  getFolderShare,
  reorderFavoriteItems,
  updateFavoriteFolder,
  updateFavoriteItem,
  type FavoriteFolder,
  type FavoriteItem,
  type FolderShareInfo,
} from '@/api/favorites'

const favorites = useFavoritesStore()
const router = useRouter()
const folders = computed(() => favorites.folders)
const selectedId = ref<number | null>(null)
const foldersLoading = ref(false)
const itemsLoading = ref(false)
const items = ref<FavoriteItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
let mounted = true
let itemsRequest = 0

function viewContext() {
  const folderId = selectedId.value
  const currentPage = page.value
  const currentSize = pageSize.value
  const request = itemsRequest
  const identity = readAuthIdentity()
  return { folderId, current: () => mounted && isCurrentAuthIdentity(identity)
    && request === itemsRequest && folderId === selectedId.value
    && currentPage === page.value && currentSize === pageSize.value }
}

const activeFolder = computed(() => folders.value.find(folder => folder.id === selectedId.value) || null)

const typeNames: Record<number, string> = { 1: '单选', 2: '多选', 3: '判断', 4: '填空', 5: '简答' }
function typeName(type: number) { return typeNames[type] || '未知' }

async function loadFolders() {
  const identity = readAuthIdentity()
  foldersLoading.value = true
  try {
    await favorites.loadFolders(true)
    if (!mounted || !isCurrentAuthIdentity(identity)) return
    if (!folders.value.length) {
      selectedId.value = null
      items.value = []
      total.value = 0
      return
    }
    if (!selectedId.value || !folders.value.some(folder => folder.id === selectedId.value)) {
      selectedId.value = folders.value[0].id
    }
    // 文件夹列表已就绪，题目仍在加载时也可切换到其他夹。
    foldersLoading.value = false
    await loadItems()
  } finally {
    foldersLoading.value = false
  }
}

async function loadItems() {
  ++itemsRequest
  const context = viewContext()
  items.value = []
  clearDrag()
  if (!context.folderId) { itemsLoading.value = false; return }
  itemsLoading.value = true
  try {
    const res = await getFavoriteItems(context.folderId, page.value, pageSize.value)
    if (!context.current()) return
    items.value = res.data.data.items
    total.value = res.data.data.total
  } catch {
    // 请求拦截器展示失败；过期请求不能改变当前夹的列表和加载状态。
  } finally {
    if (context.current()) itemsLoading.value = false
  }
}

async function selectFolder(id: number) {
  if (selectedId.value === id) return
  selectedId.value = id
  page.value = 1
  await loadItems()
}

function onPage(value: number) { page.value = value; void loadItems() }
function onSize(value: number) { pageSize.value = value; page.value = 1; void loadItems() }

// 收藏夹：新建 / 编辑（改名+备注）/ 排序 / 删除
const folderDialog = ref(false)
const folderMode = ref<'create' | 'edit'>('create')
const folderForm = reactive<{ id: number | null; name: string; note: string }>({ id: null, name: '', note: '' })
const savingFolder = ref(false)

function openCreate() {
  folderMode.value = 'create'
  folderForm.id = null
  folderForm.name = ''
  folderForm.note = ''
  folderDialog.value = true
}

function openEdit(folder: FavoriteFolder) {
  folderMode.value = 'edit'
  folderForm.id = folder.id
  folderForm.name = folder.name
  folderForm.note = folder.note || ''
  folderDialog.value = true
}

async function saveFolder() {
  if (!folderForm.name.trim()) { ElMessage.warning('请填写收藏夹名称'); return }
  savingFolder.value = true
  try {
    if (folderMode.value === 'create') {
      const res = await createFavoriteFolder({ name: folderForm.name.trim(), note: folderForm.note.trim() || null })
      folderDialog.value = false
      await favorites.loadFolders(true)
      selectedId.value = res.data.data!.id
      page.value = 1
      await loadItems()
    } else if (folderForm.id !== null) {
      await updateFavoriteFolder(folderForm.id, { name: folderForm.name.trim(), note: folderForm.note.trim() || null })
      folderDialog.value = false
      await favorites.loadFolders(true)
    }
  } finally {
    savingFolder.value = false
  }
}

async function moveFolder(index: number, delta: number) {
  const target = index + delta
  if (target < 0 || target >= folders.value.length) return
  const ordered = [...folders.value]
  const [moved] = ordered.splice(index, 1)
  ordered.splice(target, 0, moved)
  await Promise.all(ordered.map((folder, position) =>
    updateFavoriteFolder(folder.id, { sort: position })))
  await favorites.loadFolders(true)
}

async function removeFolder(folder: FavoriteFolder) {
  try {
    await ElMessageBox.confirm(
      '删除「' + folder.name + '」会同时移除其中的 ' + folder.items_count + ' 条收藏（题目本身不受影响）。',
      '删除收藏夹', { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  await deleteFavoriteFolder(folder.id)
  if (selectedId.value === folder.id) selectedId.value = null
  await loadFolders()
}

// 夹内题目：拖拽排序（同页内）+ 备注 / 取消收藏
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

async function onDrop(index: number) {
  const context = viewContext()
  const from = dragIndex.value
  clearDrag()
  if (from === null || from === index || !context.folderId || itemsLoading.value
    || items.value.some(item => item.folder_id !== context.folderId)) return
  const ordered = [...items.value]
  const [moved] = ordered.splice(from, 1)
  ordered.splice(index, 0, moved)
  items.value = ordered
  await reorderFavoriteItems(context.folderId, ordered.map(item => item.id))
  if (context.current()) await loadItems()
}

async function moveItem(index: number, delta: number) {
  const context = viewContext()
  const target = index + delta
  if (target < 0 || target >= items.value.length || !context.folderId || itemsLoading.value
    || items.value.some(item => item.folder_id !== context.folderId)) return
  const ordered = [...items.value]
  const [moved] = ordered.splice(index, 1)
  ordered.splice(target, 0, moved)
  items.value = ordered
  await reorderFavoriteItems(context.folderId, ordered.map(item => item.id))
  if (context.current()) await loadItems()
}

const noteDialog = ref(false)
const noteItem = ref<FavoriteItem | null>(null)
const itemNote = ref('')
const savingNote = ref(false)

function openItemNote(item: FavoriteItem) {
  if (!ownsItem(item)) return
  noteItem.value = item
  itemNote.value = item.note || ''
  noteDialog.value = true
}

async function saveItemNote() {
  if (!noteItem.value || !ownsItem(noteItem.value)) return
  const context = viewContext()
  savingNote.value = true
  try {
    await updateFavoriteItem(noteItem.value.id, { note: itemNote.value.trim() || null })
    if (!context.current()) return
    noteDialog.value = false
    await loadItems()
  } finally {
    savingNote.value = false
  }
}

async function removeItem(item: FavoriteItem) {
  if (!ownsItem(item)) return
  const context = viewContext()
  await favorites.remove(item.question_id, item.folder_id)
  if (!context.current()) return
  await loadItems()
}

function ownsItem(item: FavoriteItem) {
  return !itemsLoading.value && item.folder_id === selectedId.value
    && items.value.some(row => row.id === item.id && row.folder_id === item.folder_id)
}

/** 一键组卷 / 一键练习：带上收藏夹 id 跳到目标页，由目标页预填。 */
function composeFromFolder() {
  if (!selectedId.value) return
  void router.push({ path: '/papers/new', query: { favorite_folder_id: String(selectedId.value) } })
}

function practiceFolder() {
  if (!selectedId.value) return
  void router.push({ path: '/practice', query: { favorite_folder_id: String(selectedId.value) } })
}

// 分享收藏夹（公开只读页，答案默认隐藏）
const shareDialog = ref(false)
const shareLoading = ref(false)
const shareSaving = ref(false)
const shareInfo = ref<FolderShareInfo | null>(null)
const sharePassword = ref('')
const shareExpire = ref<number | null>(null)
const shareUrl = computed(() => shareInfo.value
  ? window.location.origin + shareInfo.value.url : '')

function formatTime(value: string) {
  return formatDateTime(value)
}

async function openShare() {
  if (!selectedId.value) return
  shareDialog.value = true
  shareLoading.value = true
  sharePassword.value = ''
  shareExpire.value = null
  try {
    const res = await getFolderShare(selectedId.value)
    shareInfo.value = res.data.data
  } catch {
    shareInfo.value = null
  } finally {
    shareLoading.value = false
  }
}

async function saveShare() {
  if (!selectedId.value) return
  shareSaving.value = true
  try {
    const res = await createFolderShare(selectedId.value, {
      password: sharePassword.value.trim() || null,
      expire_hours: shareExpire.value,
    })
    shareInfo.value = res.data.data
    sharePassword.value = ''
    ElMessage.success('分享链接已更新')
  } finally {
    shareSaving.value = false
  }
}

async function copyShareLink() {
  if (!shareUrl.value) return
  try {
    await navigator.clipboard.writeText(shareUrl.value)
    ElMessage.success('链接已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选中链接复制')
  }
}

async function revokeShare() {
  if (!selectedId.value) return
  try {
    await ElMessageBox.confirm('撤销后旧链接立即失效，是否继续？', '撤销分享链接',
      { confirmButtonText: '撤销', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  await deleteFolderShare(selectedId.value)
  shareInfo.value = null
  ElMessage.success('分享链接已撤销')
}

watch([selectedId, page, pageSize], ([folderId], [oldFolderId]) => {
  ++itemsRequest
  items.value = []
  if (folderId !== oldFolderId) total.value = 0
  noteDialog.value = false
  noteItem.value = null
  shareDialog.value = false
  shareInfo.value = null
  clearDrag()
}, { flush: 'sync' })
onBeforeUnmount(() => { mounted = false; ++itemsRequest })
onMounted(loadFolders)
</script>

<style scoped>
.favorites-page { max-width: 1600px; margin: 0 auto; padding: 0 0 24px; }
.page-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
.page-head h2 { margin: 0 0 4px; font-size: var(--text-xl); }
.page-head .sub { margin: 0; color: var(--color-text-tertiary); font-size: var(--text-sm); }
.layout { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 16px; align-items: start; }
.folder-pane { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: 8px; }
.folder-row { display: flex; align-items: center; gap: 6px; width: 100%; border: 0; background: transparent; padding: 8px 8px; border-radius: var(--radius-sm); cursor: pointer; text-align: left; color: var(--color-text-primary); }
.folder-row:hover { background: var(--color-bg-hover); }
.folder-row.active { background: var(--color-primary-light); color: var(--color-primary); font-weight: 600; }
.folder-row .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.folder-row .count { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.folder-row .ops { display: none; gap: 2px; }
.folder-row:hover .ops, .folder-row.active .ops { display: flex; }
.folder-row .ops button { border: 0; background: transparent; color: var(--color-text-tertiary); cursor: pointer; font-size: var(--text-xs); padding: 0 2px; }
.folder-row .ops button:hover { color: var(--color-primary); }
.item-pane { min-width: 0; }
.item-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.item-head .sub { margin-left: 8px; color: var(--color-text-tertiary); font-size: var(--text-sm); }
.head-actions { display: flex; gap: 6px; }
.share-body { min-height: 120px; }
.share-label { margin: 0 0 6px; color: var(--color-text-secondary); font-size: var(--text-sm); }
.share-link { display: flex; gap: 8px; margin-bottom: 6px; }
.share-hint { margin: 0 0 14px; color: var(--color-text-tertiary); font-size: var(--text-xs); }
.share-form { margin-top: 8px; }
.item-list { display: flex; flex-direction: column; gap: 8px; }
.item-card { background: var(--color-bg-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: 10px 12px; }
.item-card:hover { border-color: var(--color-primary); }
.item-card { cursor: grab; }
.item-card.dragging { opacity: .45; }
.item-card.dragover { border-color: var(--color-primary); box-shadow: 0 0 0 2px var(--color-primary-light); }
.drag-handle { color: var(--color-text-tertiary); cursor: grab; letter-spacing: -1px; user-select: none; }
.item-meta { display: flex; align-items: center; gap: 8px; color: var(--color-text-tertiary); font-size: var(--text-xs); margin-bottom: 6px; }
.item-meta .sp { flex: 1; }
.stem { line-height: 1.7; }
.note { margin: 8px 0 0; padding: 6px 8px; background: var(--color-bg-hover); border-radius: var(--radius-sm); color: var(--color-text-secondary); font-size: var(--text-sm); }
.item-ops { display: flex; justify-content: flex-end; gap: 6px; margin-top: 8px; }
.pager { margin-top: 12px; justify-content: flex-end; }
.empty { color: var(--color-text-tertiary); text-align: center; padding: 24px 8px; font-size: var(--text-sm); }
</style>
