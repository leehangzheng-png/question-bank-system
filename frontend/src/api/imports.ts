import apiClient, { type ApiResponse } from './client'

// Types for file import
export interface ParsedQuestionItem {
  index: number
  type: number
  content: string
  options?: string[]
  answer: string | string[] | boolean
  difficulty: number
  explanation?: string
  subject?: string
  tags?: string[]
  status: 'valid' | 'duplicate' | 'error'
  error_msg?: string
}

export interface ImportResult {
  filename: string
  format: string
  total: number
  success: number
  fail: number
  duplicates_skipped?: number | null
  errors?: Array<{ row: number; reason: string }> | null
  import_id: number
  backup_id?: number | null
}

export interface ImportParseError {
  row: number
  reason: string
}

export interface ImportPreviewItem {
  token: string
  row: number
  content: string
  is_duplicate: boolean
  duplicate_of_row?: number | null
  type: number
  difficulty: number
  subject_id: number | null
  content_full: string
  options: string[] | null
  answer: string | string[] | boolean
  explanation: string | null
  uncertain: boolean
  answer_reviewed?: boolean
  image_urls: string[]
  image_error?: string | null
}

export interface ImportPreview {
  dedup_scope?: 'global' | 'subject'
  duplicate_policy?: 'skip' | 'keep'
  filename: string
  format: string
  source_fingerprint: string
  total_count: number
  duplicate_count: number
  parse_error_count: number
  parse_errors: ImportParseError[]
  items: ImportPreviewItem[]
}

export interface CsvImportOptions {
  encoding: 'auto' | 'utf-8-sig' | 'utf-8' | 'gbk' | 'gb18030'
  delimiter: 'auto' | ',' | '\t' | ';' | '|'
}

export interface FileDedupOptions {
  dedup_scope: 'global' | 'subject'
  duplicate_policy: 'skip' | 'keep'
  subject_id?: number | null
}

// Types for AI smart parse
export interface SmartParseQuestion {
  sourceFields?: Pick<SmartParseQuestion, 'content_full' | 'options' | 'answer' | 'explanation'>
  image_urls?: string[]
  index: number
  type: number
  type_name: string
  difficulty: number
  content: string
  content_full: string
  options: string[] | null
  answer: string | string[] | boolean
  explanation: string | null
  token: string
  uncertain: boolean  // AI 无法确定答案时标记为 true
  answer_reviewed?: boolean  // 不确定答案经人工核验后才允许确认
  /**
   * 预览期行级内容缺陷码（P2）。判据只在后端 preview_defects 一处，
   * 前端拿到的就是它，不再自己算第二套；这里只负责翻成人话与挡住勾选。
   */
  defects?: string[]
}

export interface SmartParseResponse {
  review_available?: boolean
  mode?: 'ai' | 'heuristic' | 'mixed' | 'vision_ai' | 'vision_mixed'
  extraction?: {
    method?: 'native_word' | 'local_ocr'; formula_count?: number; review_required?: boolean
    mtef_formula_count?: number
    math_ocr?: { engine: 'pix2text-1.1.7-mfr-1.5'; formula_count: number; formula_fallback_count: number }
    merged_solution_sections?: boolean
    source_question_ids?: { index: number; section: string; type: number; number: number; has_solution: boolean }[]
    vision?: { attempted: number; succeeded: number; fallback: number; model: string; review_required: boolean
      option_images?: number; retry_limit?: number
      usage?: { requests: number; responses_with_usage: number; input_tokens: number | null; output_tokens: number | null; complete: boolean }
    }
  }
  unassigned_image_urls?: string[]
  /** 被行级门禁挡下的题号（1 基，与 selected_indices 同义） */
  blocked_indices?: number[]
  warning?: string
  total_count: number
  questions: SmartParseQuestion[]
  session_id?: string
  image_urls?: string[]
  image_count?: number
  draft_id?: string
  version?: number
}

// ---- File import APIs ----
export function parseImportFile(file: File, csvOptions: CsvImportOptions, signal?: AbortSignal, dedup?: FileDedupOptions) {
  const formData = new FormData()
  formData.append('file', file)
  return apiClient.post<ApiResponse<ImportPreview>>('/imports/preview', formData, {
    signal,
    headers: { 'Content-Type': 'multipart/form-data' },
    params: {
      format: 'auto',
      csv_encoding: csvOptions.encoding,
      csv_delimiter: csvOptions.delimiter,
      ...dedup,
    },
  })
}

// 后端 /imports/confirm 为 multipart 协议：重新上传文件 + token 过滤
export function confirmImport(
  file: File,
  selectedTokens: string[],
  format: string,
  sourceFingerprint: string,
  subjectId?: number | null,
  tagIds?: number[],
  csvOptions?: CsvImportOptions,
  shouldReportError?: () => boolean,
  editedQuestions?: QuickImportQuestion[],
  dedup?: FileDedupOptions,
) {
  const fd = new FormData()
  fd.append('file', file)
  fd.append('selected_tokens', JSON.stringify(selectedTokens))
  fd.append('subject_id', subjectId ? String(subjectId) : '')
  fd.append('tag_ids', JSON.stringify(tagIds || []))
  fd.append('format', format || 'auto')
  fd.append('source_fingerprint', sourceFingerprint)
  fd.append('csv_encoding', csvOptions?.encoding || 'auto')
  fd.append('csv_delimiter', csvOptions?.delimiter || 'auto')
  if (editedQuestions) fd.append('edited_questions', JSON.stringify(editedQuestions))
  if (dedup) {
    fd.append('dedup_scope', dedup.dedup_scope)
    fd.append('duplicate_policy', dedup.duplicate_policy)
  }
  return apiClient.post<ApiResponse<ImportResult>>('/imports/confirm', fd, {
    shouldReportError,
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

// ---- AI Smart Parse APIs ----
export function smartParseText(text: string, signal?: AbortSignal) {
  return apiClient.post<ApiResponse<SmartParseResponse>>('/imports/smart-parse', { text }, { signal })
}

export function smartParseConfirm(data: import('./smartTextConfirmPayload').SmartTextConfirmPayload, shouldReportError?: () => boolean) {
  return apiClient.post<ApiResponse<ImportResult>>('/imports/smart-parse/confirm', data, { shouldReportError })
}

// ---- Smart Doc Import (Word/PDF) ----
export function smartDocParse(file: File, shouldReportError?: () => boolean) {
  const formData = new FormData()
  formData.append('file', file)
  return apiClient.post<ApiResponse<SmartParseResponse>>('/imports/smart-doc', formData, {
    shouldReportError,
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 240000,
  })
}

export function smartDocConfirm(sessionId: string, selectedIndices: number[], subjectId?: number | null, tagIds?: number[], shouldReportError?: () => boolean, review?: { version: number; requestId: string }) {
  return apiClient.post<ApiResponse<ImportResult>>('/imports/smart-doc/confirm', {
    session_id: sessionId,
    selected_indices: selectedIndices,
    subject_id: subjectId || null,
    tag_ids: tagIds || [],
    ...(review ? { review_version: review.version, request_id: review.requestId } : {}),
  }, { timeout: 30000, shouldReportError })
}

export interface DocumentReviewQuestion extends SmartParseQuestion {
  answer_status: 'missing' | 'pending' | 'reviewed'
  imported: boolean
  import_blocked?: boolean
}
export interface DocumentReviewDraft {
  session_id: string
  version: number
  status: 'ready' | 'confirming' | 'completed' | 'cancelled' | 'expired'
  expires_at: string
  retry_allowed?: boolean
  questions: DocumentReviewQuestion[]
  image_urls: string[]
  image_count: number
  unassigned_image_urls: string[]
  remaining: number
  reviewed: number
  blocked_indices: number[]
  batches: Record<string, { status: 'confirming' | 'completed'; parameters: { version: number; indices: number[]; subject_id: number | null; tag_ids: number[] } }>
}
export interface DocumentReviewEdit {
  type: number
  difficulty: number
  content_full: string
  options: string[] | null
  answer: unknown
  explanation: string | null
}
export function getDocumentDraft(sessionId: string, signal?: AbortSignal) {
  return apiClient.get<ApiResponse<DocumentReviewDraft>>(`/imports/smart-doc/${sessionId}/draft`, { signal })
}
export function saveDocumentDraft(sessionId: string, version: number, index: number, fields: DocumentReviewEdit, shouldReportError?: () => boolean) {
  return apiClient.put<ApiResponse<DocumentReviewDraft>>(`/imports/smart-doc/${sessionId}/draft`, { version, index, ...fields }, { shouldReportError })
}
export function reviewDocumentQuestion(sessionId: string, version: number, index: number, shouldReportError?: () => boolean) {
  return apiClient.post<ApiResponse<DocumentReviewDraft>>(`/imports/smart-doc/${sessionId}/draft/review`, { version, index }, { shouldReportError })
}

export interface DocumentSolutionSplit {
  answer: string
  explanation: string
}
export function previewDocumentSolutionSplit(sessionId: string, version: number, index: number, fields: DocumentReviewEdit, shouldReportError?: () => boolean) {
  return apiClient.post<ApiResponse<DocumentSolutionSplit>>(`/imports/smart-doc/${sessionId}/draft/split`, { version, index, ...fields }, { shouldReportError })
}

export interface SmartDocStatus {
  session_id: string
  status: 'ready' | 'confirming' | 'completed' | 'cancelled' | 'expired'
  result: ImportResult | null
  confirmation: {
    selected_indices: number[]
    subject_id: number | null
    tag_ids: number[]
  } | null
}

export function getSmartDocStatus(sessionId: string, signal?: AbortSignal) {
  return apiClient.get<ApiResponse<SmartDocStatus>>(`/imports/smart-doc/${sessionId}`, { signal })
}

export function cancelSmartDocImport(sessionId: string, background = false) {
  return apiClient.delete<ApiResponse<{ session_id: string }>>(`/imports/smart-doc/${sessionId}`, {
    ignoreErrorStatuses: background ? [400, 404] : [],
  })
}

// ---- Quick Import ----
export interface QuickImportQuestion {
  index: number
  type: number
  difficulty: number
  content: string
  content_full: string
  options?: string[] | null
  answer: string | string[] | boolean
  explanation?: string | null
  token: string
  answer_reviewed?: boolean
}

export interface QuickImportRequest {
  questions: QuickImportQuestion[]
  subject_id?: number | null
  tag_ids?: number[]
}

export function quickImport(data: QuickImportRequest) {
  return apiClient.post<ApiResponse<ImportResult>>('/imports/quick-import', data)
}

// ---- History ----
export interface ImportHistoryItem {
  id: number
  filename: string
  format: string
  total_count: number
  success_count: number
  fail_count: number
  backup_id: number | null
  owner_id: number | null
  source_digest: string | null
  source_kind: 'file' | 'text' | 'manual' | 'draft_snapshot' | 'exchange' | null
  duplicates_skipped: number | null
  errors: ImportParseError[] | null
  created_at: string
}

export function getImportHistory(signal?: AbortSignal, shouldReportError?: () => boolean) {
  return apiClient.get<ApiResponse<ImportHistoryItem[]>>('/imports/history', { signal, shouldReportError })
}

// ---- 批量导入批次（P3 外壳）----
export type BatchStatus = 'queued' | 'running' | 'cancelling' | 'completed' | 'failed' | 'cancelled'

export interface BatchSummary {
  batch_id: string
  status: BatchStatus
  corpus_root: string
  source_version_policy: 'analysis_only' | 'paper_only' | 'pair_merge'
  dedup_scope: string
  duplicate_policy: string
  subject_id: number
  tag_ids: number[]
  auto_review: boolean
  budget_snapshot: Record<string, number | string>
  total_items: number
  succeeded: number
  skipped: number
  failed: number
  pending: number
  questions_expected: number
  questions_imported: number
  questions_skipped: number
  marker_mismatch: number
  by_skip_code: Record<string, number>
  elapsed_sec: number
  created_at: string | null
  started_at: string | null
  finished_at: string | null
  error_code: string | null
  lease_until: string | null
  can_resume: boolean
}

export interface BatchListItem {
  batch_id: string
  status: BatchStatus
  corpus_root: string
  source_version_policy: string
  auto_review: boolean
  total_items: number
  succeeded: number
  skipped: number
  failed: number
  created_at: string | null
  started_at: string | null
  finished_at: string | null
}

export interface BatchItemRow {
  ordinal: number
  rel_path: string
  sha256: string
  container: string
  status: 'pending' | 'running' | 'imported' | 'skipped' | 'failed'
  policy_decision: string | null
  skip_code: string | null
  skip_reason: string | null
  error_code: string | null
  error_message: string | null
  preview_questions: number
  imported_questions: number
  skipped_questions: number
  blocked_rows: number
  unknown_answer_rows: number
  numbering_markers: number
  split_blocks: number
  row_skip_codes: Record<string, string>
  elapsed_sec: number
  session_id: string | null
  import_record_id: number | null
  backup_id: string | null
}

export interface BatchCreatePayload {
  corpus_root: string
  patterns: string[]
  source_version_policy: 'analysis_only' | 'paper_only'
  dedup_scope: 'global'
  duplicate_policy: 'skip'
  subject_id: number
  tag_ids: number[]
  request_id: string
  auto_review: boolean
}

export function listImportBatches(params: { status?: string; limit?: number; offset?: number } = {},
                                 signal?: AbortSignal) {
  return apiClient.get<ApiResponse<{ batches: BatchListItem[]; total: number }>>(
    '/imports/batch', { params, signal })
}

export function createImportBatch(payload: BatchCreatePayload, signal?: AbortSignal) {
  return apiClient.post<ApiResponse<BatchSummary>>('/imports/batch', payload, { signal })
}

export function getImportBatch(batchId: string, signal?: AbortSignal) {
  return apiClient.get<ApiResponse<BatchSummary>>(`/imports/batch/${batchId}`, { signal })
}

export function listImportBatchItems(batchId: string,
                                     params: { status?: string; limit?: number; offset?: number } = {},
                                     signal?: AbortSignal) {
  return apiClient.get<ApiResponse<{ items: BatchItemRow[]; total: number }>>(
    `/imports/batch/${batchId}/items`, { params, signal })
}

export function cancelImportBatch(batchId: string, signal?: AbortSignal) {
  return apiClient.post<ApiResponse<BatchSummary>>(`/imports/batch/${batchId}/cancel`, {}, { signal })
}

export function resumeImportBatch(batchId: string, signal?: AbortSignal) {
  return apiClient.post<ApiResponse<BatchSummary>>(`/imports/batch/${batchId}/resume`, {}, { signal })
}
