import apiClient, { type ApiResponse, type PaginatedData } from './client'

export interface WrongBookItem {
  id: number
  question_id: number
  content: string
  options: string[] | null
  images: string[] | null
  type: number
  difficulty: number
  subject_id: number
  subject_name: string | null
  answer: unknown
  explanation: string | null
  collected_at: string
}

export function listWrongBook(page: number = 1, pageSize: number = 10) {
  return apiClient.get<ApiResponse<PaginatedData<WrongBookItem>>>('/wrong-book', {
    params: { page, page_size: pageSize },
  })
}

export function addWrongBookItem(questionId: number) {
  return apiClient.post<ApiResponse<{ question_id: number; created: boolean }>>(
    `/wrong-book/${questionId}`
  )
}

export function removeWrongBookItem(questionId: number) {
  return apiClient.delete<ApiResponse<null>>( `/wrong-book/${questionId}` )
}
