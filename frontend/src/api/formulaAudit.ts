import apiClient, { type ApiResponse } from './client'

/** 公式体检：五类常见问题（与 utils/mathText.ts 同一套扫描规则）。 */
export interface FormulaIssue {
  question_id: number
  field_name: 'content' | 'option' | 'explanation' | 'answer'
  field_label: string
  kind: 'unclosed' | 'empty' | 'braces' | 'glued' | 'delimiter'
  kind_label: string
  detail: string
  snippet: string
}

export interface FormulaAuditSummary {
  scanned_questions: number
  formula_questions: number
  scanned_fields: number
  issue_count: number
  by_kind: Record<string, number>
}

export interface FormulaAuditData {
  summary: FormulaAuditSummary
  items: FormulaIssue[]
  total: number
  page: number
  page_size: number
  kind: string | null
}

export interface FormulaAuditQuery {
  subject_id?: number | null
  type?: number | null
  kind?: string | null
  page?: number
  page_size?: number
}

export function auditFormulas(query: FormulaAuditQuery = {}, signal?: AbortSignal) {
  const params: Record<string, number | string> = {}
  if (query.subject_id != null) params.subject_id = query.subject_id
  if (query.type != null) params.type = query.type
  if (query.kind) params.kind = query.kind
  if (query.page != null) params.page = query.page
  if (query.page_size != null) params.page_size = query.page_size
  return apiClient.get<ApiResponse<FormulaAuditData>>('/formula-audit/', { params, signal })
}
