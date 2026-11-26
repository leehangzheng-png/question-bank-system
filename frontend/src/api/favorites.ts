import apiClient, { type ApiResponse, type PaginatedData } from './client'
import type { AxiosRequestConfig } from 'axios'

export interface FavoriteFolder {
  id: number
  name: string
  note: string | null
  sort: number
  items_count: number
  created_at: string
  updated_at: string
}

export interface FavoriteItem {
  id: number
  folder_id: number
  question_id: number
  note: string | null
  sort: number
  created_at: string
  type: number
  content: string
  options: string[] | null
  images: string[] | null
  difficulty: number
  answer_status: 'unknown' | 'confirmed'
  subject_name: string | null
}

export interface FavoriteStatus {
  question_id: number
  folder_ids: number[]
}

export function getFavoriteFolders(config?: AxiosRequestConfig) {
  return apiClient.get<ApiResponse<FavoriteFolder[]>>('/favorites/folders', config)
}

export function createFavoriteFolder(data: { name: string; note?: string | null }, config?: AxiosRequestConfig) {
  return apiClient.post<ApiResponse<FavoriteFolder>>('/favorites/folders', data, config)
}

export function updateFavoriteFolder(id: number, data: { name?: string; note?: string | null; sort?: number }) {
  return apiClient.patch<ApiResponse<FavoriteFolder>>(`/favorites/folders/${id}`, data)
}

export function deleteFavoriteFolder(id: number) {
  return apiClient.delete<ApiResponse<null>>(`/favorites/folders/${id}`)
}

export function getFavoriteItems(folderId: number, page = 1, pageSize = 20) {
  return apiClient.get<ApiResponse<PaginatedData<FavoriteItem>>>(`/favorites/folders/${folderId}/items`, {
    params: { page, page_size: pageSize },
  })
}

export function addFavoriteItem(data: { folder_id: number; question_id: number; note?: string | null }, config?: AxiosRequestConfig) {
  return apiClient.post<ApiResponse<{ id: number; folder_id: number; question_id: number; note: string | null; sort: number; created: boolean }>>(
    '/favorites/items', data, config)
}

export function removeFavoriteItem(folderId: number, questionId: number, config?: AxiosRequestConfig) {
  return apiClient.delete<ApiResponse<null>>(`/favorites/items/${folderId}/${questionId}`, config)
}

export function updateFavoriteItem(itemId: number, data: { note?: string | null; sort?: number }) {
  return apiClient.patch<ApiResponse<{ id: number; note: string | null; sort: number }>>(`/favorites/items/${itemId}`, data)
}

export function reorderFavoriteItems(folderId: number, itemIds: number[]) {
  return apiClient.post<ApiResponse<null>>('/favorites/items/reorder', { folder_id: folderId, item_ids: itemIds })
}

export function getFavoriteStatus(questionIds: number[], config?: AxiosRequestConfig) {
  return apiClient.get<ApiResponse<FavoriteStatus[]>>('/favorites/status', {
    ...config,
    params: { question_ids: questionIds.join(',') },
  })
}

export interface FolderShareInfo {
  token: string
  url: string
  password_protected: boolean
  expires_at: string | null
}

export function getFolderShare(folderId: number) {
  return apiClient.get<ApiResponse<FolderShareInfo>>(`/favorites/folders/${folderId}/share`)
}

export function createFolderShare(folderId: number, data: { password?: string | null; expire_hours?: number | null }) {
  return apiClient.post<ApiResponse<FolderShareInfo>>(`/favorites/folders/${folderId}/share`, data)
}

export function deleteFolderShare(folderId: number) {
  return apiClient.delete<ApiResponse<null>>(`/favorites/folders/${folderId}/share`)
}
