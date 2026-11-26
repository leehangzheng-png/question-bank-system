import apiClient, { type ApiResponse } from './client'
import type { ImportResult } from './imports'
import { withMetadataRefresh } from '@/utils/metadataChanges'

export interface ExchangePreview {
  filename: string
  source_fingerprint: string
  question_count: number
  subject_count: number
  tag_count: number
  image_count: number
  unknown_count: number
}

export async function previewPackage(file: File, signal?: AbortSignal, shouldReportError?: () => boolean) {
  const form = new FormData()
  form.append('file', file)
  const response = await apiClient.post<ApiResponse<ExchangePreview>>('/exchange/preview', form, {
    signal, shouldReportError, headers: { 'Content-Type': 'multipart/form-data' } })
  const data = response.data.data
  if (!data || typeof data.filename !== 'string' || !/^[0-9a-f]{64}$/.test(data.source_fingerprint)
    || ![data.question_count, data.subject_count, data.tag_count, data.image_count, data.unknown_count]
      .every(value => Number.isSafeInteger(value) && value >= 0 && value <= 10000)
    || data.question_count === 0 || data.subject_count === 0 || data.unknown_count > data.question_count) {
    throw new Error('题库包预览响应无效，请重新预览')
  }
  return response
}

export function confirmPackage(file: File, fingerprint: string, shouldReportError?: () => boolean) {
  const form = new FormData()
  form.append('file', file)
  form.append('source_fingerprint', fingerprint)
  const request = apiClient.post<ApiResponse<ImportResult>>('/exchange/confirm', form, {
    timeout: 120000, shouldReportError, headers: { 'Content-Type': 'multipart/form-data' } })
    .then(response => {
      const result = response.data.data
      if (!result || result.format !== 'qbank' || !Number.isSafeInteger(result.import_id) || result.import_id <= 0
        || !Number.isSafeInteger(result.success) || result.success <= 0 || result.total !== result.success || result.fail !== 0) {
        throw new Error('导入结果未确认，请使用原文件重试')
      }
      return response
    })
  return withMetadataRefresh(request, { subjects: true, tags: true, questions: true })
}
