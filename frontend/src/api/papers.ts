import apiClient, { type ApiResponse, type PaginatedData } from './client'

export interface PaperItem {
  id: number
  version: number
  title: string
  description?: string | null
  question_count: number
  total_score: number
  time_limit_minutes?: number | null
  created_at: string
  updated_at: string
}

export interface QuestionScoreItem {
  qid: number
  score: number
}

export interface PaperCreate {
  title: string
  description?: string | null
  question_ids_order: QuestionScoreItem[]
  time_limit_minutes?: number | null
}

export interface PaperUpdate {
  version: number
  question_ids_order?: QuestionScoreItem[]
  title?: string
  description?: string | null
  time_limit_minutes?: number | null
}

export interface PaperDetail extends PaperItem {
  questions: { qid: number; score: number; id: number; type: number; content: string }[]
}

// CRUD
export function getPapers(page = 1, pageSize = 20) {
  return apiClient.get<ApiResponse<PaginatedData<PaperItem>>>('/papers/', { params: { page, page_size: pageSize } })
}

export function getPaper(id: number) {
  return apiClient.get<ApiResponse<PaperDetail>>(`/papers/${id}`)
}

export function createPaper(data: PaperCreate) {
  return apiClient.post<ApiResponse<PaperItem>>('/papers/', data)
}

export function updatePaper(id: number, data: PaperUpdate) {
  return apiClient.put<ApiResponse<PaperItem>>(`/papers/${id}`, data)
}

export function deletePaper(id: number, version: number) {
  return apiClient.delete<ApiResponse<null>>(`/papers/${id}`, { params: { version } })
}

// Question management
export function addQuestionsToPaper(id: number, items: QuestionScoreItem[], version: number) {
  return apiClient.post<ApiResponse<PaperItem>>(`/papers/${id}/add-questions`, { items, version })
}

export function removeQuestionsFromPaper(id: number, qids: number[], version: number) {
  return apiClient.post<ApiResponse<PaperItem>>(`/papers/${id}/remove-questions`, { qids, version })
}

export function reorderPaperQuestions(id: number, items: QuestionScoreItem[], version: number) {
  return apiClient.post<ApiResponse<PaperItem>>(`/papers/${id}/reorder`, { items, version })
}

// Export
export function exportPaper(
  id: number, format: 'pdf' | 'docx', includeAnswers = false, watermark = true,
  imageScale: 'small' | 'medium' | 'large' = 'medium',
) {
  return apiClient.post(`/papers/${id}/export`,
    { format, include_answers: includeAnswers, watermark, image_scale: imageScale },
    { responseType: 'blob' })
}
/** 让后端用导出器排版后逐页栅格化：预览分页 == 导出分页（所见即所得）。 */
export function previewPaperPages(body: {
  title: string
  total_score: number
  time_limit_minutes: number | null
  image_scale: 'small' | 'medium' | 'large'
  questions: { content: string; options?: string[] | null; images?: (string | undefined)[] | null; type: number; score: number }[]
}) {
  return apiClient.post<ApiResponse<{ page_count: number; width: number; height: number; pages: string[] }>>(
    '/papers/preview-pages', body,
  )
}