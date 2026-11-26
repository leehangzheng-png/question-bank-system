import apiClient, { type ApiResponse } from './client'

export interface OverviewStats {
  total_questions: number
  total_subjects: number
  total_tags: number
  last_import_time: string | null
}

export interface TypeDistribution {
  type: number
  type_name: string
  count: number
  percentage: number
}

export interface DifficultyDistribution {
  difficulty: number
  label: string
  count: number
}

export interface SubjectRanking {
  subject_id: number
  subject_name: string
  count: number
}

export function getOverview() {
  return apiClient.get<ApiResponse<OverviewStats>>('/stats/overview')
}

export function getTypeDistribution() {
  return apiClient.get<ApiResponse<TypeDistribution[]>>('/stats/by-type')
}

export function getDifficultyDistribution() {
  return apiClient.get<ApiResponse<DifficultyDistribution[]>>('/stats/by-difficulty')
}

export function getSubjectTop(limit: number = 10) {
  return apiClient.get<ApiResponse<SubjectRanking[]>>('/stats/by-subject', { params: { limit } })
}

export interface TagRanking {
  tag_id: number
  tag_name: string
  count: number
}

export interface ChapterRanking {
  subject_id: number
  subject_name: string
  parent_name: string | null
  count: number
}

/**
 * 标签 Top N：同一道题有多个标签时各计一次，是「考点热度」不是互斥分布。
 * prefix 用来把「知识点:…」与「章:…」分开——后者会和「章节 Top 10」重复。
 */
export function getTagTop(limit: number = 10, prefix?: string | null) {
  const params: Record<string, string | number> = { limit }
  if (prefix) params.prefix = prefix
  return apiClient.get<ApiResponse<TagRanking[]>>('/stats/by-tag', { params })
}

/** 章节（叶子科目）Top N：带上级学科名，避免同名章节混淆。 */
export function getChapterTop(limit: number = 10) {
  return apiClient.get<ApiResponse<ChapterRanking[]>>('/stats/by-chapter', { params: { limit } })
}
