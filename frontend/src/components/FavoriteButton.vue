<!--
  收藏星标：点开选择收藏夹（可多选、可新建）。
  勾选即生效（写库后由 store 更新状态），不依赖弹层内的临时状态——
  弹层重绘/重挂时不会把刚勾上的收藏覆盖掉。点击自身 stop，避免触发行点击。
-->
<template>
  <el-popover v-if="favorites" v-model:visible="visible" placement="bottom-end" :width="300"
    trigger="click" popper-class="favorite-popover" @show="onShow">
    <template #reference>
      <el-button text class="favorite-trigger" :class="{ on: favorite }" :title="favorite ? '管理收藏' : '收藏题目'"
        data-testid="favorite-trigger" @click.stop>
        <span class="star">{{ favorite ? '★' : '☆' }}</span>
        <span v-if="withText" class="label">{{ favorite ? '已收藏' : '收藏' }}</span>
      </el-button>
    </template>

    <div class="favorite-panel" v-loading="loading">
      <div class="panel-head">
        <span>收藏到</span>
        <span v-if="folderIds.length" class="hint">已选 {{ folderIds.length }} 个收藏夹</span>
      </div>
      <div v-if="folders.length" class="folder-list">
        <el-checkbox v-for="folder in folders" :key="folder.id" class="folder-item"
          :model-value="folderIds.includes(folder.id)" :disabled="pending"
          @change="checked => toggleFolder(folder.id, Boolean(checked))">
          {{ folder.name }}
          <span class="count">{{ folder.items_count }}</span>
        </el-checkbox>
      </div>
      <p v-else class="empty">还没有收藏夹，先新建一个。</p>

      <div class="create-row">
        <el-input v-model="newFolderName" size="small" maxlength="50" placeholder="新建收藏夹名称"
          @keyup.enter="createFolder" />
        <el-button size="small" @click="createFolder" :disabled="!newFolderName.trim() || pending">新建</el-button>
      </div>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { getActivePinia } from 'pinia'
import { ElMessage } from 'element-plus'
import { useFavoritesStore } from '@/stores/favorites'
import { createFavoriteFolder } from '@/api/favorites'
import { isCurrentAuthIdentity, readAuthIdentity } from '@/utils/authSession'

const props = defineProps<{ questionId: number; withText?: boolean }>()
// 组件也用于纯渲染的测试挂载（没有 Pinia）：此时不渲染星标，避免 "no active Pinia" 报错。
const favorites = getActivePinia() ? useFavoritesStore() : null
const visible = ref(false)
const loading = ref(false)
const pending = ref(false)
const newFolderName = ref('')
let mounted = true
onBeforeUnmount(() => { mounted = false })

const folders = computed(() => favorites?.folders ?? [])
const favorite = computed(() => favorites?.isFavorite(props.questionId) ?? false)
const folderIds = computed(() => favorites?.folderIdsOf(props.questionId) ?? [])

async function onShow() {
  if (!favorites) return
  const identity = readAuthIdentity()
  loading.value = true
  try {
    await favorites.loadFolders()
    if (!mounted || !isCurrentAuthIdentity(identity)) return
    await favorites.loadStatus([props.questionId])
  } catch { /* 错误由请求拦截器提示；浮层仍可关闭 */ }
  finally {
    loading.value = false
  }
}

async function toggleFolder(folderId: number, checked: boolean) {
  if (!favorites) return
  pending.value = true
  try {
    if (checked) await favorites.add(props.questionId, folderId)
    else await favorites.remove(props.questionId, folderId)
  } finally {
    pending.value = false
  }
}

async function createFolder() {
  if (!favorites) return
  const name = newFolderName.value.trim()
  if (!name) return
  const identity = readAuthIdentity()
  const current = () => mounted && isCurrentAuthIdentity(identity)
  pending.value = true
  try {
    const res = await createFavoriteFolder({ name }, { canSendForSession: current, shouldReportError: current })
    if (!current()) return
    const folder = res.data.data!
    await favorites.loadFolders(true)
    if (!current()) return
    await favorites.add(props.questionId, folder.id)
    if (!current()) return
    newFolderName.value = ''
    ElMessage.success('已收藏到「' + folder.name + '」')
  } catch { /* 错误由请求拦截器提示 */ }
  finally { pending.value = false }
}
</script>

<style scoped>
.favorite-trigger { padding: 4px 6px; color: var(--color-text-tertiary); }
.favorite-trigger .star { font-size: 16px; line-height: 1; }
.favorite-trigger.on { color: var(--color-warning); }
.favorite-trigger .label { margin-left: 4px; }
.panel-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.panel-head .hint { color: var(--color-text-tertiary); font-size: var(--text-xs); }
.folder-list { display: flex; flex-direction: column; max-height: 220px; overflow-y: auto; }
.folder-item { height: 30px; margin-right: 0; }
.folder-item .count { margin-left: 6px; color: var(--color-text-tertiary); font-size: var(--text-xs); }
.empty { color: var(--color-text-tertiary); font-size: var(--text-sm); margin: 6px 0; }
.create-row { display: flex; gap: 6px; margin: 10px 0 2px; }
</style>
