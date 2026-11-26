import apiClient, { type ApiResponse } from './client'
import { withMetadataRefresh } from '@/utils/metadataChanges'

export interface SubjectItem {
  id: number
  name: string
  parent_id: number | null
  sort: number
  children?: SubjectItem[]
  question_count?: number
  created_at: string
}

export interface SubjectCreate {
  name: string
  parent_id?: number | null
}

export interface SubjectUpdate {
  name?: string
  parent_id?: number | null
  sort?: number
}

export function getSubjectTree(signal?: AbortSignal, shouldReportError?: () => boolean) {
  return apiClient.get<ApiResponse<SubjectItem[]>>('/subjects/tree', { signal, shouldReportError })
}

export function getSubjects(signal?: AbortSignal) {
  return apiClient.get<ApiResponse<SubjectItem[]>>('/subjects/', { signal })
}

export function getSubject(id: number) {
  return apiClient.get<ApiResponse<SubjectItem>>(`/subjects/${id}`)
}

export function createSubject(data: SubjectCreate, shouldReportError?: () => boolean) {
  return withMetadataRefresh(apiClient.post<ApiResponse<SubjectItem>>('/subjects/', data, { shouldReportError }), { subjects: true, questions: true })
}

export function updateSubject(id: number, data: SubjectUpdate) {
  return withMetadataRefresh(apiClient.put<ApiResponse<SubjectItem>>(`/subjects/${id}`, data), { subjects: true, questions: true })
}

export function deleteSubject(id: number) {
  return withMetadataRefresh(apiClient.delete<ApiResponse<null>>(`/subjects/${id}`), { subjects: true, questions: true, deletedSubjectId: id })
}

export function moveSubject(id: number, data: { parent_id: number | null; sort: number }) {
  return withMetadataRefresh(apiClient.put<ApiResponse<SubjectItem>>(`/subjects/${id}/move`, null, { params: data }), { subjects: true })
}
