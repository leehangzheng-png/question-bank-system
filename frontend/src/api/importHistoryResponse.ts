import type { ImportHistoryItem } from './imports'

const object = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
const integer = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value)
const nullableInteger = (value: unknown) => value === null || integer(value)
const nullableString = (value: unknown) => value === null || typeof value === 'string'

/** Reject protocol drift instead of presenting a failed read as an empty history. */
export function parseImportHistoryResponse(value: unknown): ImportHistoryItem[] {
  if (!object(value) || value.code !== 0 || typeof value.msg !== 'string'
    || !Array.isArray(value.data) || !value.data.every(isHistoryItem)) {
    throw new Error('导入记录响应格式错误')
  }
  return value.data
}

function isHistoryItem(value: unknown): value is ImportHistoryItem {
  return object(value)
    && integer(value.id) && typeof value.filename === 'string' && typeof value.format === 'string'
    && integer(value.total_count) && integer(value.success_count) && integer(value.fail_count)
    && nullableInteger(value.backup_id) && nullableInteger(value.owner_id)
    && nullableInteger(value.duplicates_skipped) && nullableString(value.source_digest)
    && (value.source_kind === null || (typeof value.source_kind === 'string'
      && ['file', 'text', 'manual', 'draft_snapshot', 'exchange'].includes(value.source_kind)))
    && typeof value.created_at === 'string'
    && (value.errors === null || (Array.isArray(value.errors) && value.errors.every(error =>
      object(error) && integer(error.row) && typeof error.reason === 'string')))
}
