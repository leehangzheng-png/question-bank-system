import { defineStore } from 'pinia'
import { onScopeDispose, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { isCurrentAuthIdentity, readAuthIdentity } from '@/utils/authSession'
import {
  addFavoriteItem,
  createFavoriteFolder,
  getFavoriteFolders,
  getFavoriteStatus,
  removeFavoriteItem,
  type FavoriteFolder,
} from '@/api/favorites'

/**
 * 收藏状态缓存：文件夹列表 + 当前页题目的收藏夹归属。
 * 星标按钮、收藏夹页面、题库列表共用；写操作后同步更新本地缓存，避免整页重拉。
 */
export const useFavoritesStore = defineStore('favorites', () => {
  const folders = ref<FavoriteFolder[]>([])
  const status = ref<Record<number, number[]>>({})
  let foldersLoaded = false
  let owner = readAuthIdentity()
  let generation = 0
  let foldersRequest = 0

  function syncOwner() {
    if (!isCurrentAuthIdentity(owner)) reset()
  }

  function operation() {
    syncOwner()
    const identity = owner
    const ticket = generation
    const current = () => ticket === generation && isCurrentAuthIdentity(identity)
    return { current, config: { canSendForSession: current, shouldReportError: current } }
  }

  function storageChanged(event: StorageEvent) {
    if (event.storageArea === localStorage && (!event.key || ['auth_token', 'auth_session', 'auth_user'].includes(event.key))) syncOwner()
  }
  window.addEventListener('auth-session-changed', syncOwner)
  window.addEventListener('storage', storageChanged)
  onScopeDispose(() => {
    reset()
    window.removeEventListener('auth-session-changed', syncOwner)
    window.removeEventListener('storage', storageChanged)
  })

  async function loadFolders(force = false) {
    const op = operation()
    if (foldersLoaded && !force) return folders.value
    const request = ++foldersRequest
    const res = await getFavoriteFolders(op.config)
    if (!op.current() || request !== foldersRequest) return folders.value
    folders.value = res.data.data || []
    foldersLoaded = true
    return folders.value
  }

  async function loadStatus(questionIds: number[]) {
    const op = operation()
    const ids = [...new Set(questionIds.filter(id => Number.isInteger(id) && id > 0))]
    if (!ids.length) return
    try {
      const res = await getFavoriteStatus(ids, op.config)
      if (!op.current()) return
      const rows = res.data.data || []
      const next = { ...status.value }
      for (const id of ids) next[id] = []
      for (const row of rows) next[row.question_id] = row.folder_ids
      status.value = next
    } catch {
      // 星标是辅助信息：拉取失败保留旧状态，不打断列表浏览（错误由拦截器提示）
    }
  }

  function folderIdsOf(questionId: number): number[] {
    syncOwner()
    return status.value[questionId] || []
  }

  function isFavorite(questionId: number): boolean {
    return folderIdsOf(questionId).length > 0
  }

  async function ensureDefaultFolder(): Promise<FavoriteFolder | null> {
    const op = operation()
    await loadFolders()
    if (!op.current()) return null
    const existing = folders.value.find(folder => folder.name === '默认收藏')
    if (existing) return existing
    const res = await createFavoriteFolder({ name: '默认收藏' }, op.config)
    if (!op.current()) return null
    const folder = res.data.data!
    folders.value = [...folders.value, folder]
    return folder
  }

  async function add(questionId: number, folderId: number) {
    const op = operation()
    await addFavoriteItem({ folder_id: folderId, question_id: questionId }, op.config)
    if (!op.current()) return
    const current = folderIdsOf(questionId)
    if (!current.includes(folderId)) status.value = { ...status.value, [questionId]: [...current, folderId] }
    await loadFolders(true)
  }

  async function remove(questionId: number, folderId: number) {
    const op = operation()
    await removeFavoriteItem(folderId, questionId, op.config)
    if (!op.current()) return
    const current = folderIdsOf(questionId).filter(id => id !== folderId)
    status.value = { ...status.value, [questionId]: current }
    await loadFolders(true)
  }

  async function setMembership(questionId: number, folderIds: number[]) {
    const op = operation()
    const current = folderIdsOf(questionId)
    for (const folderId of folderIds) {
      if (!op.current()) return
      if (!current.includes(folderId)) await add(questionId, folderId)
    }
    for (const folderId of current) {
      if (!op.current()) return
      if (!folderIds.includes(folderId)) await remove(questionId, folderId)
    }
  }

  /** 快捷收藏：没有收藏夹时自动建「默认收藏」。 */
  async function toggleDefault(questionId: number) {
    const op = operation()
    const current = folderIdsOf(questionId)
    if (current.length) {
      for (const folderId of current) {
        if (!op.current()) return
        await remove(questionId, folderId)
      }
      if (!op.current()) return
      ElMessage.success('已取消收藏')
      return
    }
    const folder = await ensureDefaultFolder()
    if (!folder || !op.current()) return
    await add(questionId, folder.id)
    if (!op.current()) return
    ElMessage.success('已加入「默认收藏」')
  }

  function reset() {
    generation++
    foldersRequest++
    owner = readAuthIdentity()
    folders.value = []
    status.value = {}
    foldersLoaded = false
  }

  return {
    folders,
    status,
    loadFolders,
    loadStatus,
    folderIdsOf,
    isFavorite,
    ensureDefaultFolder,
    add,
    remove,
    setMembership,
    toggleDefault,
    reset,
  }
})
