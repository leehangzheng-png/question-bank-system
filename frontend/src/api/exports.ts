import apiClient, { type ApiResponse, type PaginatedData } from './client'
import { normalizeQuestionFilter, type QuestionFilter } from './questionFilters'
import type { AxiosRequestConfig } from 'axios'

type SessionGuard = AxiosRequestConfig['canSendForSession']

export type ExportFormat = 'xlsx' | 'csv' | 'json' | 'docx' | 'pdf' | 'pptx' | 'qbank'
export type ExportScope = 'all' | 'filtered' | 'selected'
export type ExportTaskStatus = 'queued' | 'running' | 'cancelling' | 'succeeded' | 'failed' | 'cancelled' | 'timed_out' | 'expired'

export type ExportFilters = QuestionFilter

export type ExportSelection = { scope: 'all' }
  | { scope: 'filtered'; filters: ExportFilters }
  | { scope: 'selected'; question_ids: number[] }

export interface ExportTaskParameters {
  format: ExportFormat
  selection: ExportSelection
  watermark: boolean
}

export interface ExportTaskInput extends ExportTaskParameters { request_id: string }
export interface ExportTask {
  id: string
  status: ExportTaskStatus
  format: ExportFormat
  phase: string
  total_count: number
  processed_count: number
  created_at: string
  started_at: string | null
  finished_at: string | null
  expires_at: string
  error_code: string | null
  error_message: string | null
  can_download: boolean
}

export function buildExportSelection(scope: ExportScope, filters?: ExportFilters, selectedIds?: number[], semanticIds?: number[] | null): ExportSelection {
  if (scope === 'filtered' && semanticIds !== undefined) {
    if (semanticIds === null) throw new Error('语义结果尚未就绪，请先完成搜索')
    if (semanticIds.length === 0) throw new Error('当前语义结果为空，请重新搜索')
    return buildExportSelection('selected', undefined, semanticIds)
  }
  if (scope === 'selected') {
    if (!selectedIds?.length) throw new Error('请先勾选要导出的题目')
    if (selectedIds.some(id => !Number.isSafeInteger(id) || id <= 0)) throw new Error('勾选题目标识无效，请重新勾选')
    return { scope, question_ids: [...new Set(selectedIds)].sort((a, b) => a - b) }
  }
  if (scope === 'filtered') return { scope, filters: normalizeQuestionFilter(filters) }
  if (scope !== 'all') throw new Error('请选择有效的导出范围')
  return { scope }
}

export function previewExportCount(selection: ExportSelection) {
  return apiClient.post<ApiResponse<{ count: number }>>('/exports/preview-count', selection)
}
export function createExportTask(input: ExportTaskInput, canSendForSession?: SessionGuard) {
  return apiClient.post<ApiResponse<ExportTask>>('/exports/tasks', input, { canSendForSession })
}
export function getExportTask(id: string, canSendForSession?: SessionGuard) {
  return apiClient.get<ApiResponse<ExportTask>>(`/exports/tasks/${id}`, { canSendForSession })
}
export function listExportTasks(page = 1, pageSize = 10, canSendForSession?: SessionGuard) {
  return apiClient.get<ApiResponse<PaginatedData<ExportTask>>>('/exports/tasks', { params: { page, page_size: pageSize }, canSendForSession })
}
export function cancelExportTask(id: string) {
  return apiClient.post<ApiResponse<ExportTask>>(`/exports/tasks/${id}/cancel`)
}
export function downloadExportTask(id: string) {
  return apiClient.get<Blob>(`/exports/tasks/${id}/download`, { responseType: 'blob' })
}
