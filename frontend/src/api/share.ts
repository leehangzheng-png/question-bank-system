import apiClient, { type ApiResponse } from './client'

export interface CreateShareResponse {
  id: number
  token: string
  url: string
  password_protected: boolean
  expires_at: string | null
}

export interface SharedQuestionResponse {
  id: number
  content: string
  type: number
  type_name: string
  options: string[] | null
  answer: string
  explanation: string | null
  images: (string | null)[]
  share_token: string | null
  need_password: boolean
}

export function createShare(questionId: number, password?: string, expireHours?: number) {
  return apiClient.post<ApiResponse<CreateShareResponse>>(`/share/${questionId}`, { password, expire_hours: expireHours })
}

export function getSharedQuestion(token: string) {
  return apiClient.get<ApiResponse<SharedQuestionResponse>>(`/share/${token}`, { authMode: 'public' })
}

export function verifySharePassword(token: string, password: string) {
  return apiClient.post<ApiResponse<SharedQuestionResponse>>(`/share/${token}/verify`, { password }, { authMode: 'public' })
}

export function listShares(questionId: number) {
  return apiClient.get<ApiResponse<CreateShareResponse[]>>(`/share/list/${questionId}`)
}

export function deleteShare(token: string) {
  return apiClient.delete<ApiResponse<null>>(`/share/${token}`)
}
