/**
 * 后端返回的时间是「不带时区的 UTC」（如 `2026-11-16T15:56:00`）。
 *
 * 直接 `slice(0, 16)` 会把它当本地时间显示，用户看到的时间比真实时刻早 8 小时（Asia/Shanghai）；
 * 直接 `new Date(value)` 同样按本地解析。所以这里统一补一个 `Z` 再转本地，除非字符串自带时区。
 */
export function formatDateTime(value?: string | null, options: { seconds?: boolean } = {}): string {
  if (!value) return ''
  const hasZone = /[zZ]$|[+-]\d{2}:?\d{2}$/.test(value)
  const date = new Date(hasZone ? value : value + 'Z')
  if (Number.isNaN(date.getTime())) return value.replace('T', ' ').slice(0, 16)
  if (options.seconds === false) {
    return date.toLocaleString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', hour12: false })
  }
  return date.toLocaleString()
}