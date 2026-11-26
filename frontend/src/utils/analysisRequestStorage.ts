import type { AnalysisApplyRequest } from '../api/analyze'

const key = (userId: number) => `analysis-request:v1:${userId}`
export function newAnalysisRequestId(): string {
  // Works on local-network HTTP pages, where randomUUID may be unavailable.
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6]! & 0x0f) | 0x40
  bytes[8] = (bytes[8]! & 0x3f) | 0x80
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}
export function readAnalysisRequest(userId: number): AnalysisApplyRequest | null {
  if (!userId) return null
  try {
    // Each tab owns its uncertain request; refresh retains it without another
    // tab overwriting or clearing the UUID after an unrelated success.
    const raw = sessionStorage.getItem(key(userId))
    if (!raw || raw.length > 4096) return null
    const value = JSON.parse(raw) as Partial<AnalysisApplyRequest>
    if (value.apply !== true || value.subject_policy !== 'preserve' || typeof value.request_id !== 'string' ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.request_id) ||
        !Array.isArray(value.question_ids) || !value.question_ids.length || value.question_ids.length > 20 ||
        value.question_ids.some(id => !Number.isSafeInteger(id) || id <= 0) ||
        new Set(value.question_ids).size !== value.question_ids.length) return null
    return { apply: true, subject_policy: 'preserve', request_id: value.request_id, question_ids: [...value.question_ids] }
  } catch { return null }
}

export function saveAnalysisRequest(userId: number, request: AnalysisApplyRequest | null): boolean {
  if (!userId) return false
  try {
    if (request) sessionStorage.setItem(key(userId), JSON.stringify(request))
    else sessionStorage.removeItem(key(userId))
    return true
  } catch { return false }
}
