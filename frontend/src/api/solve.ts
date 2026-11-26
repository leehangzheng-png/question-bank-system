import apiClient, { type ApiResponse } from './client'

export interface SolveResponse {
  question_id: number
  solution: string
}

export function solveQuestion(questionId: number) {
  return apiClient.post<ApiResponse<SolveResponse>>(`/solve/${questionId}`)
}
