import { normalizeQuestionFilter, type QuestionFilter } from '../api/questionFilters'

export interface QuestionQuery {
  mode: 'keyword' | 'semantic'
  filters: QuestionFilter
  page: number
  pageSize: number
}
const key = (owner: number) => `question-query:v1:${owner}`
const positive = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0
const rating = (value: unknown) => positive(value) && value <= 5

export function readQuestionQuery(owner: number): QuestionQuery | null {
  if (!positive(owner)) return null
  try {
    const raw = sessionStorage.getItem(key(owner))
    if (!raw || raw.length > 8192) return null
    const value = JSON.parse(raw) as QuestionQuery
    if (!value || !['keyword', 'semantic'].includes(value.mode) || !positive(value.page) || value.page > 1000000 ||
        ![10, 20, 50, 100].includes(value.pageSize) || !value.filters || typeof value.filters !== 'object' || Array.isArray(value.filters)) return null
    const filters = value.filters
    if ((filters.keyword != null && (typeof filters.keyword !== 'string' || Array.from(filters.keyword).length > 2000)) ||
        (filters.subject_id != null && !positive(filters.subject_id)) || (filters.type != null && !rating(filters.type)) ||
        (filters.answer_status != null && !['unknown', 'confirmed'].includes(filters.answer_status)) ||
        (filters.difficulty != null && (!Array.isArray(filters.difficulty) || filters.difficulty.length > 5 || !filters.difficulty.every(rating))) ||
        (filters.tag_ids != null && (!Array.isArray(filters.tag_ids) || filters.tag_ids.length > 100 || !filters.tag_ids.every(positive))) ||
        (filters.favorite_folder_ids != null && (!Array.isArray(filters.favorite_folder_ids) ||
          filters.favorite_folder_ids.length > 100 || !filters.favorite_folder_ids.every(positive)))) return null
    return { mode: value.mode, filters: normalizeQuestionFilter(filters), page: value.page, pageSize: value.pageSize }
  } catch { return null }
}

export function saveQuestionQuery(owner: number, value: QuestionQuery): void {
  if (!positive(owner)) return
  try { sessionStorage.setItem(key(owner), JSON.stringify(value)) }
  catch { /* Storage is optional; the in-memory query remains usable. */ }
}
