import apiClient, { type ApiResponse, type PaginatedData } from './client'
import type { QuestionListQuery } from './questionFilters'
import { withMetadataRefresh } from '@/utils/metadataChanges'

export interface QuestionItem {
  image_revision: number
  id: number
  type: number
  content: string
  options: string[] | null
  answer: string | string[] | boolean | null
  answer_status: 'unknown' | 'confirmed'
  answer_review_original?: unknown
  difficulty: number
  explanation: string | null
  images: string[] | null
  subject_id: number | null
  subject_name?: string | null
  tags?: { id: number; name: string }[]
  created_at: string
  updated_at: string
}

/** Lightweight rows returned by the paginated endpoint, not editable details. */
export interface QuestionListItem extends Omit<QuestionItem,
  'options' | 'explanation' | 'images' | 'tags' | 'answer_review_original'> {
  tag_names: string[]
  /** 仅在请求带 with_detail=true 时返回（组卷需要看全题） */
  options?: string[] | null
  /** 与 options 同一规则：题面里的 {{img:N}} 要靠它原位显示原图 */
  images?: string[] | null
}

export type QuestionSearchParams = QuestionListQuery

export interface QuestionCreate {
  image_draft_id?: string
  type: number
  content: string
  options?: string[]
  answer: string | string[] | boolean
  difficulty: number
  explanation?: string
  subject_id?: number | null
  tag_ids?: number[]
  images?: string[]
}

export interface QuestionUpdate extends Partial<QuestionCreate> {
  id: number
}

export function getQuestions(params: QuestionSearchParams, signal?: AbortSignal) {
  return apiClient.get<ApiResponse<PaginatedData<QuestionListItem>>>('/questions/', { params, signal })
}

export function getQuestion(id: number, signal?: AbortSignal) {
  return apiClient.get<ApiResponse<QuestionItem>>(`/questions/${id}`, { signal })
}

export function createQuestion(data: QuestionCreate, shouldReportError?: () => boolean) {
  return withMetadataRefresh(apiClient.post<ApiResponse<QuestionItem>>('/questions/', data, { shouldReportError }), { subjects: true })
}

export function updateQuestion(id: number, data: Partial<QuestionCreate>, shouldReportError?: () => boolean) {
  return withMetadataRefresh(apiClient.put<ApiResponse<QuestionItem>>(`/questions/${id}`, data, { shouldReportError }), { subjects: true })
}

export function deleteQuestion(id: number) {
  return withMetadataRefresh(apiClient.delete<ApiResponse<null>>(`/questions/${id}`), { subjects: true })
}

export function batchDeleteQuestions(ids: number[]) {
  return withMetadataRefresh(apiClient.post<ApiResponse<null>>('/questions/batch-delete', { ids }), { subjects: true })
}

// ---- AI Semantic Search ----
export interface SemanticSearchParams {
  query: string
  top_k?: number
  subject_id?: number | null
  type?: number | null
  difficulty?: number | number[] | null
  tag_ids?: number[]
  answer_status?: 'unknown' | 'confirmed' | null
}

export interface SemanticSearchResult {
  question_id: number
  content: string
  score: number
  type: number
  difficulty: number
  content_hash?: string
  subject_id: number
  answer_status: 'unknown' | 'confirmed'
  images: string[]
  tags: { id: number; name: string }[]
}

export function semanticSearch(params: SemanticSearchParams, signal?: AbortSignal) {
  return apiClient.post<ApiResponse<SemanticSearchResult[]>>('/semantic-search/', params, { signal })
}
