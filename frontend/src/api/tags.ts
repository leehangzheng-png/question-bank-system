import apiClient, { type ApiResponse } from './client'
import { withMetadataRefresh } from '@/utils/metadataChanges'

export interface TagItem {
  id: number
  name: string
  created_at: string
}

export interface TagCreate {
  name: string
}

export interface TagUpdate {
  name: string
}

export function getTags(signal?: AbortSignal) {
  return apiClient.get<ApiResponse<TagItem[]>>('/tags/', { signal })
}

export function getTag(id: number) {
  return apiClient.get<ApiResponse<TagItem>>(`/tags/${id}`)
}

export function createTag(data: TagCreate) {
  return withMetadataRefresh(apiClient.post<ApiResponse<TagItem>>('/tags/', data), { tags: true, questions: true })
}

export function updateTag(id: number, data: TagUpdate) {
  return withMetadataRefresh(apiClient.put<ApiResponse<TagItem>>(`/tags/${id}`, data), { tags: true, questions: true })
}

export function deleteTag(id: number) {
  return withMetadataRefresh(apiClient.delete<ApiResponse<null>>(`/tags/${id}`), { tags: true, questions: true, deletedTagId: id })
}

// ---------------------------------------------------------------
// 标签治理：疑似重复 → 合并 → 撤销
// ---------------------------------------------------------------

export interface TagUsage {
  id: number
  name: string
  count: number
}

export interface TagMergeCandidate {
  source: TagUsage
  target: TagUsage
  reason: 'same_name' | 'similar'
  score: number
}

export interface TagMergeLog {
  id: number
  source_tag_id: number
  source_name: string
  target_tag_id: number
  target_name: string
  moved_count: number
  restore_scope: 'source_snapshot' | 'recorded_only'
  restore_count: number
  created_at: string
  undone_at: string | null
}

export function getMergeCandidates() {
  return apiClient.get<ApiResponse<TagMergeCandidate[]>>('/tags/merge-candidates')
}

export function mergeTags(data: { source_id: number; target_id: number }) {
  // 被合并掉的标签会消失：顺手告诉列表把筛选里的这个 id 摘掉，避免"筛了个不存在的标签"
  return withMetadataRefresh(apiClient.post<ApiResponse<{ log: TagMergeLog; moved: number }>>('/tags/merge', data),
    { tags: true, questions: true, deletedTagId: data.source_id })
}

export function getTagMerges(limit = 20, offset = 0) {
  return apiClient.get<ApiResponse<TagMergeLog[]>>('/tags/merges', { params: { limit, offset } })
}

export function undoTagsMerge(logId: number) {
  return withMetadataRefresh(apiClient.post<ApiResponse<{ tag_id: number; name: string; restored: number; log: TagMergeLog }>>(
    `/tags/merges/${logId}/undo`), { tags: true, questions: true })
}
