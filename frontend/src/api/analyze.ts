import apiClient, { type ApiResponse } from './client'

export interface AnalyzeResult {
  question_id: number
  knowledge_points: string[]
  suggested_tags: string[]
  suggested_subject: string
  difficulty_assessment: number
}

export interface BatchAnalyzeResult {
  results: AnalyzeResult[]
  applied_tags: number
  applied_subjects: number
  request_id: string | null
}

export interface AnalysisApplyRequest {
  question_ids: number[]
  apply: true
  request_id: string
  subject_policy: 'preserve'
}

export function analyzeQuestion(id: number) {
  return apiClient.post<ApiResponse<AnalyzeResult>>(`/analyze/${id}`)
}

export function batchAnalyze(request: AnalysisApplyRequest | { question_ids: number[]; apply: false }) {
  return apiClient.post<ApiResponse<BatchAnalyzeResult>>('/analyze/batch', request)
}
