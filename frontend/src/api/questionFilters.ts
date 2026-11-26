/** Shared list/export filter semantics; wire names stay compatible. */
export interface QuestionFilter {
  answer_status?: 'unknown' | 'confirmed' | null
  keyword?: string
  type?: number | null
  subject_id?: number | null
  difficulty?: number | number[]
  tag_ids?: number[]
  /** 收藏夹筛选：只筛当前用户自己的收藏夹（服务端按登录用户校验） */
  favorite_folder_ids?: number[]
}

export interface QuestionListQuery {
  answer_status?: 'unknown' | 'confirmed'
  keyword?: string
  type?: number
  subject_id?: number | null
  difficulty?: number | string
  tag_id?: number | string
  favorite_folder_id?: number | string
  page?: number
  page_size?: number
  /** 返回完整题干 + 选项 + 图片路径（题库主页/组卷需要完整题目时显式索取） */
  with_detail?: boolean
}

export function normalizeQuestionFilter(filters: QuestionFilter = {}): QuestionFilter {
  const known = ['keyword', 'type', 'subject_id', 'difficulty', 'tag_ids', 'favorite_folder_ids', 'answer_status']
  if (Object.keys(filters).some(key => !known.includes(key))) throw new Error('未知筛选参数，请检查字段名称')
  const normalized: QuestionFilter = {}
  if (filters.answer_status) normalized.answer_status = filters.answer_status
  if (filters.keyword) normalized.keyword = filters.keyword
  if (filters.type != null) normalized.type = filters.type
  if (filters.subject_id != null) normalized.subject_id = filters.subject_id
  if (filters.difficulty != null) {
    const values = Array.isArray(filters.difficulty) ? filters.difficulty : [filters.difficulty]
    if (values.length) normalized.difficulty = [...new Set(values)].sort((a, b) => a - b)
  }
  if (filters.tag_ids?.length) normalized.tag_ids = [...new Set(filters.tag_ids)].sort((a, b) => a - b)
  if (filters.favorite_folder_ids?.length) {
    normalized.favorite_folder_ids = [...new Set(filters.favorite_folder_ids)].sort((a, b) => a - b)
  }
  return normalized
}

export function questionListParams(filters: QuestionFilter, pagination: Pick<QuestionListQuery, 'page' | 'page_size'> = {}): QuestionListQuery {
  const normalized = normalizeQuestionFilter(filters)
  const query: QuestionListQuery = { ...pagination }
  if (normalized.answer_status) query.answer_status = normalized.answer_status
  if (normalized.keyword) query.keyword = normalized.keyword
  if (normalized.type != null) query.type = normalized.type
  if (normalized.subject_id != null) query.subject_id = normalized.subject_id
  if (normalized.difficulty != null) query.difficulty = Array.isArray(normalized.difficulty)
    ? normalized.difficulty.join(',') : normalized.difficulty
  if (normalized.tag_ids?.length) query.tag_id = normalized.tag_ids.join(',')
  if (normalized.favorite_folder_ids?.length) {
    query.favorite_folder_id = normalized.favorite_folder_ids.join(',')
  }
  return query
}
