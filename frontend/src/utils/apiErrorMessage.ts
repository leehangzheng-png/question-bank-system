/** Only a server-issued UUID is suitable for user-visible log correlation. */
function requestId(value: unknown): string | undefined {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
    ? value.toLowerCase() : undefined
}

export function apiErrorMessage(body: unknown, headerId: unknown, fallback: string): string {
  const data = body !== null && typeof body === 'object' && !Array.isArray(body)
    ? body as Record<string, unknown> : undefined
  const reason = typeof data?.msg === 'string' && data.msg.trim() ? data.msg : fallback
  const identifier = requestId(headerId) ?? requestId(data?.request_id)
  return identifier ? `${reason}\n请求编号：${identifier}` : reason
}
