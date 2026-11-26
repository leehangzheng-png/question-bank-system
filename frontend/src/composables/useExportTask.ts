import { computed, onScopeDispose, ref } from 'vue'
import { isAxiosError } from 'axios'
import { createExportTask, getExportTask, listExportTasks, cancelExportTask, downloadExportTask,
  type ExportTask, type ExportTaskInput, type ExportTaskParameters } from '@/api/exports'
import { getAuthUserId, readPendingExportTasks, savePendingExportTasks } from '@/utils/exportTaskStorage'
import { isCurrentAuthIdentity, readAuthIdentity, type AuthIdentity } from '@/utils/authSession'

export const isActiveExport = (task: ExportTask) => ['queued', 'running', 'cancelling'].includes(task.status)
const parametersKey = ({ format, selection, watermark }: ExportTaskParameters) => JSON.stringify({ format, selection, watermark })
function newRequestId(): string {
  // getRandomValues remains available on supported ordinary HTTP origins.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6]! & 0x0f) | 0x40
  bytes[8] = (bytes[8]! & 0x3f) | 0x80
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}
export function exportErrorMessage(error: unknown): string {
  if (isAxiosError(error)) return error.message || error.response?.data?.msg || '网络错误，请重试'
  return error instanceof Error ? error.message : '导出操作失败，请重试'
}

export function useExportTask(userId: number) {
  const task = ref<ExportTask | null>(null)
  const recentTasks = ref<ExportTask[]>([])
  const pending = ref(false)
  const error = ref('')
  const uncertain = ref<ExportTaskInput[]>(readPendingExportTasks(userId).requests)
  const hasUnconfirmed = computed(() => uncertain.value.length > 0)
  let visible = false
  let mounted = true
  let timer: ReturnType<typeof setTimeout> | undefined
  let failures = 0
  let creation: Promise<void> | undefined
  let restoration: Promise<void> | undefined
  const owner = readAuthIdentity()
  const current = (identity?: AuthIdentity) => mounted && userId > 0 && getAuthUserId() === userId
    && isCurrentAuthIdentity(owner, identity)

  function persist() {
    if (!current()) return false
    return savePendingExportTasks(userId, { version: 1, taskId: task.value?.id, requests: uncertain.value })
  }
  function dispose() {
    visible = false
    clearTimeout(timer)
    timer = undefined
  }
  function clearSession() {
    dispose()
    task.value = null
    recentTasks.value = []
    uncertain.value = []
    error.value = ''
  }
  window.addEventListener('auth-cleared', clearSession)
  onScopeDispose(() => {
    mounted = false
    dispose()
    window.removeEventListener('auth-cleared', clearSession)
  })

  async function refreshRecent() {
    if (!current()) return
    const response = await listExportTasks(1, 10, current)
    if (current()) recentTasks.value = response.data.data.items
  }
  function schedule() {
    clearTimeout(timer)
    if (!visible || !current() || !task.value || !isActiveExport(task.value)) return
    timer = setTimeout(poll, Math.min(10000, 2000 * 2 ** failures))
  }
  async function poll() {
    const id = task.value?.id
    if (!visible || !current() || !id) return
    try {
      const response = await getExportTask(id, current)
      if (!visible || !current() || task.value?.id !== id) return
      task.value = response.data.data
      failures = 0
      error.value = ''
      persist()
      await refreshRecent()
    } catch (cause) {
      if (current() && task.value?.id === id) {
        failures = Math.min(failures + 1, 3)
        error.value = exportErrorMessage(cause)
      }
    } finally { schedule() }
  }

  async function submit(request: ExportTaskInput) {
    if (!current()) return
    let response
    try { response = await createExportTask(request, current) }
    catch (cause) {
      if (current() && isAxiosError(cause) && cause.response && cause.response.status >= 400
          && cause.response.status < 500 && cause.response.status !== 429) {
        uncertain.value = uncertain.value.filter(item => item.request_id !== request.request_id)
        persist()
      }
      throw cause
    }
    if (!current()) return
    task.value = response.data.data
    uncertain.value = uncertain.value.filter(item => item.request_id !== request.request_id)
    persist()
    failures = 0
    await refreshRecent()
    schedule()
  }
  async function create(input: ExportTaskParameters): Promise<void> {
    if (creation) return creation
    if (!current() || pending.value) return
    creation = (async () => {
      pending.value = true
      error.value = ''
      try {
        const existing = uncertain.value.find(item => parametersKey(item) === parametersKey(input))
        const request: ExportTaskInput = existing || { ...input, request_id: newRequestId() }
        if (!existing) uncertain.value.push(request)
        if (!persist()) throw new Error('无法保存导出请求，请检查浏览器存储后重试')
        await submit(request)
      } catch (cause) {
        if (current()) error.value = exportErrorMessage(cause)
      } finally { pending.value = false }
    })()
    try { await creation } finally { creation = undefined }
  }

  async function restore(): Promise<void> {
    visible = true
    if (restoration) return restoration
    if (!current()) { clearSession(); return }
    restoration = (async () => {
      pending.value = true
      error.value = ''
      try {
        const stored = readPendingExportTasks(userId)
        uncertain.value = stored.requests
        for (const request of stored.requests) {
          if (!current()) return
          await submit(request)
        }
        if (!current()) return
        if (stored.taskId && !task.value) {
          try {
            const response = await getExportTask(stored.taskId, current)
            if (current()) task.value = response.data.data
          } catch (cause) {
            if (!isAxiosError(cause) || cause.response?.status !== 404) throw cause
          }
        }
        await refreshRecent()
        if (current() && !task.value) task.value = recentTasks.value[0] || null
        if (current() && task.value) {
          const latest = (await getExportTask(task.value.id, current)).data.data
          if (current()) { task.value = latest; persist() }
        }
        failures = 0
      } catch (cause) {
        if (current()) error.value = exportErrorMessage(cause)
      } finally { pending.value = false; schedule() }
    })()
    try { await restoration } finally { restoration = undefined }
  }

  async function cancel(id = task.value?.id) {
    if (!id || pending.value || !current()) return
    pending.value = true
    error.value = ''
    try {
      const response = await cancelExportTask(id)
      if (!current()) return
      if (task.value?.id === id) task.value = response.data.data
      await refreshRecent()
      schedule()
    } catch (cause) { if (current()) error.value = exportErrorMessage(cause) }
    finally { pending.value = false }
  }

  async function download(id = task.value?.id) {
    if (!id || pending.value || !current()) return
    pending.value = true
    error.value = ''
    let url: string | undefined
    try {
      const response = await downloadExportTask(id)
      if (!current()) return
      const result = task.value?.id === id ? task.value : recentTasks.value.find(item => item.id === id)
      url = URL.createObjectURL(response.data)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `question_bank_export_${id.slice(0, 8)}.${result?.format || 'json'}`
      document.body.appendChild(anchor)
      try { anchor.click() } finally { anchor.remove() }
    } catch (cause) {
      if (!current()) return
      error.value = exportErrorMessage(cause)
      if (isAxiosError(cause) && cause.response?.status === 410) {
        try {
          const latest = (await getExportTask(id)).data.data
          if (current() && task.value?.id === id) task.value = latest
          await refreshRecent()
        } catch (refreshError) {
          // Keep the download error even if maintenance interrupts reconciliation.
          console.warn('导出状态刷新失败', refreshError instanceof Error ? refreshError.name : 'unknown')
        }
      }
    } finally {
      if (url) URL.revokeObjectURL(url)
      pending.value = false
    }
  }

  async function selectTask(selected: ExportTask) {
    if (pending.value || !current()) return
    task.value = selected
    persist()
    failures = 0
    await poll()
  }
  return { task, recentTasks, pending, error, hasUnconfirmed, create, restore, cancel, download, dispose, selectTask }
}
