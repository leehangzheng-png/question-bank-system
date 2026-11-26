import apiClient, { type ApiResponse, type PaginatedData } from './client'

export interface FolderShareMeta {
  name: string
  note: string | null
  count: number
  password_protected: boolean
  expires_at: string | null
  need_password: boolean
}

export interface SharedFolderItem {
  id: number
  question_id: number
  type: number
  type_name: string
  content: string
  options: string[] | null
  images: string[] | null
  note: string | null
  difficulty: number
  answer: string | null
  explanation: string | null
}

export function getFolderShareMeta(token: string) {
  return apiClient.get<ApiResponse<FolderShareMeta>>(`/share/folder/${token}`, { authMode: 'public' })
}

export function verifyFolderShare(token: string, password: string | null) {
  return apiClient.post<ApiResponse<{ access_token: string; expires_in: number }>>(
    `/share/folder/${token}/verify`, { password }, { authMode: 'public' })
}

export function getFolderShareItems(token: string, params: {
  page?: number
  page_size?: number
  reveal?: boolean
  access?: string | null
}) {
  return apiClient.get<ApiResponse<PaginatedData<SharedFolderItem>>>(
    `/share/folder/${token}/items`, { params, authMode: 'public' })
}
