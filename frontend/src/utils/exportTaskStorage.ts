import type { ExportFilters, ExportTaskInput } from '../api/exports'

export interface ExportTaskStorageState {
  version: 1
  taskId?: string
  requests: ExportTaskInput[]
}

export const exportTaskStorageKey = (userId: number) => `export-tasks:v1:${userId}`
const formats = new Set(['xlsx', 'csv', 'json', 'docx', 'pdf', 'pptx', 'qbank'])
const positiveId = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value) && value > 0
const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)

const filterChecks: Record<keyof ExportFilters, (value: unknown) => boolean> = {
  answer_status: value => value === 'unknown' || value === 'confirmed',
  keyword: value => typeof value === 'string' && value.length <= 2000,
  type: value => positiveId(value) && value <= 5,
  subject_id: positiveId,
  difficulty: value => Array.isArray(value) && value.every(v => positiveId(v) && v <= 5),
  tag_ids: value => Array.isArray(value) && value.every(positiveId),
  favorite_folder_ids: value => Array.isArray(value) && value.every(positiveId),
}

function validRequest(value: unknown): value is ExportTaskInput {
  if (!record(value) || Object.keys(value).some(key => !['request_id', 'format', 'selection', 'watermark'].includes(key))) return false
  if (typeof value.request_id !== 'string' || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.request_id)
      || !formats.has(String(value.format)) || typeof value.watermark !== 'boolean' || !record(value.selection)) return false
  const selection = value.selection
  if (selection.scope === 'all') return Object.keys(selection).length === 1
  if (selection.scope === 'selected') return Object.keys(selection).length === 2 && Array.isArray(selection.question_ids)
    && selection.question_ids.length > 0 && selection.question_ids.every(positiveId)
  if (selection.scope !== 'filtered' || Object.keys(selection).length !== 2 || !record(selection.filters)) return false
  return Object.entries(selection.filters).every(([key, field]) =>
    Object.prototype.hasOwnProperty.call(filterChecks, key) && filterChecks[key as keyof ExportFilters](field))
}

export function getAuthUserId(): number {
  try {
    const user: unknown = JSON.parse(localStorage.getItem('auth_user') || 'null')
    return record(user) && positiveId(user.id) ? user.id : 0
  } catch { return 0 }
}

export function readPendingExportTasks(userId: number): ExportTaskStorageState {
  const empty: ExportTaskStorageState = { version: 1, requests: [] }
  if (!positiveId(userId)) return empty
  try {
    const raw = localStorage.getItem(exportTaskStorageKey(userId))
    if (!raw || raw.length > 65536) return empty
    const value: unknown = JSON.parse(raw)
    if (!record(value) || value.version !== 1 || !Array.isArray(value.requests) || value.requests.length > 20) return empty
    return { version: 1,
      taskId: typeof value.taskId === 'string' && /^[0-9a-f]{32}$/.test(value.taskId) ? value.taskId : undefined,
      requests: value.requests.filter(validRequest) }
  } catch { return empty }
}

export function savePendingExportTasks(userId: number, state: ExportTaskStorageState): boolean {
  if (!positiveId(userId)) return false
  try {
    const serialized = JSON.stringify(state)
    if (serialized.length > 65536 || state.requests.length > 20) return false
    localStorage.setItem(exportTaskStorageKey(userId), serialized)
    return true
  } catch { return false }
}

export function clearPendingExportTasks(userId: number): void {
  if (!positiveId(userId)) return
  try { localStorage.removeItem(exportTaskStorageKey(userId)) }
  catch { console.warn('无法清除当前用户的导出任务存储') }
}
