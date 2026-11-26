import apiClient, { type ApiResponse, type PaginatedData } from './client'

export interface PracticeFilters {
  subject_id?: number | null
  chapter_ids?: number[]
  type?: number
  difficulty?: number
  tag_ids?: number[]
  favorite_folder_ids?: number[]
  count?: number
}

export interface PracticeSession {
  id: number
  mode: string
  total_questions: number
  answered_count: number
  correct_count: number
  accuracy: number
  is_completed: boolean
  started_at: string
  completed_at: string | null
  remaining?: number
  skipped_count?: number
}

export interface QuestionData {
  id: number
  type: number
  difficulty: number
  content: string
  options: string[] | null
  answer: any
  explanation: string
  subject_name: string
  tags: string[]
  images: string[]
  has_image_references?: boolean
}

export type PracticeProgress = Pick<PracticeSession,
  'answered_count' | 'correct_count' | 'total_questions' | 'accuracy' | 'skipped_count'>

export interface AnswerResult {
  images?: string[]
  is_correct: boolean
  correct_answer: any
  user_answer: any
  explanation: string
  session: PracticeProgress & { is_completed: boolean }
}

export interface PracticeStats {
  total_sessions: number
  total_answers: number
  total_correct: number
  overall_accuracy: number
  avg_session_accuracy: number
  wrong_count: number
  last_practice_at: string | null
}

// Start a practice session
export function startPractice(mode: string, filters?: PracticeFilters) {
  return apiClient.post<ApiResponse<{ session: PracticeSession; current_question: QuestionData | null }>>(
    '/practice/start', { mode, filters }
  )
}

// Get session detail
export function getPracticeSession(sessionId: number) {
  return apiClient.get<ApiResponse<PracticeSession>>(`/practice/session/${sessionId}`)
}

// Get next question
export function getNextQuestion(sessionId: number) {
  return apiClient.get<ApiResponse<{ completed: boolean; current_question?: QuestionData; session: PracticeProgress }>>(
    `/practice/session/${sessionId}/next`
  )
}

// Submit answer
export function submitAnswer(sessionId: number, questionId: number, answer: any, timeSpentMs: number = 0, submissionId?: string) {
  return apiClient.post<ApiResponse<AnswerResult>>(
    `/practice/session/${sessionId}/answer`,
    { question_id: questionId, answer, time_spent_ms: timeSpentMs, submission_id: submissionId }
  )
}

// End early and settle the answers already recorded
export function finishPracticeSession(sessionId: number) {
  return apiClient.post<ApiResponse<PracticeProgress & { is_completed: boolean }>>(
    `/practice/session/${sessionId}/finish`
  )
}

// List sessions
export function listPracticeSessions(page: number = 1, pageSize: number = 20) {
  return apiClient.get<ApiResponse<PaginatedData<PracticeSession>>>('/practice/sessions', {
    params: { page, page_size: pageSize },
  })
}

// Get stats
export function getPracticeStats() {
  return apiClient.get<ApiResponse<PracticeStats>>('/practice/stats')
}
