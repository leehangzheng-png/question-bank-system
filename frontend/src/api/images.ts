import apiClient, { type ApiResponse } from './client'

export interface ImageInfo {
  path: string
  url: string
  seq: number
}

export function uploadImage(questionId: number, file: File, seq?: number, shouldReportError?: () => boolean) {
  const formData = new FormData()
  formData.append('file', file)
  if (seq !== undefined) {
    formData.append('seq', String(seq))
  }
  return apiClient.post<ApiResponse<ImageInfo>>(`/images/upload/${questionId}`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    shouldReportError,
  })
}

export function deleteImage(questionId: number, filename: string) {
  return apiClient.delete<ApiResponse<null>>(`/images/${questionId}/${filename}`)
}

export function getImageUrl(path: string) {
  return `/uploads/${path}`
}


export interface ImageDraft { id: string; question_id: number | null; expires_at: string }
export function createImageDraft(questionId: number | null, baseUpdatedAt?: string, baseRevision?: number, shouldReportError?: () => boolean) {
  return apiClient.post<ApiResponse<ImageDraft>>('/images/drafts', { question_id: questionId, base_updated_at: baseUpdatedAt, base_revision: baseRevision }, { shouldReportError })
}
export function renewImageDraft(id: string, shouldReportError?: () => boolean) {
  return apiClient.post<ApiResponse<ImageDraft>>(`/images/drafts/${id}/renew`, {}, { shouldReportError })
}
export function cancelImageDraft(id: string) {
  return apiClient.delete<ApiResponse<null>>(`/images/drafts/${id}`, { ignoreErrorStatuses: [403, 404, 409], shouldReportError: () => false })
}
export function uploadDraftImage(id: string, file: File, seq: number, shouldReportError?: () => boolean) {
  const data = new FormData()
  data.append('file', file)
  return apiClient.post<ApiResponse<ImageInfo>>(`/images/drafts/${id}/upload`, data, {
    params: { seq }, headers: { 'Content-Type': 'multipart/form-data' }, shouldReportError,
  })
}


/** Restrict authenticated blob reads to the server's internal preview namespace. */
export function getDocumentPreview(url: string, signal: AbortSignal, shouldReportError: () => boolean) {
  if (!/^\/uploads\/smart_doc\/[0-9a-f]{32}\/img_(?:0|[1-9][0-9]{0,8})\.png$/.test(url)) {
    return Promise.reject(new Error('非法文档图片地址'))
  }
  return apiClient.get<Blob>(url, { baseURL: '', responseType: 'blob', signal, shouldReportError })
}
