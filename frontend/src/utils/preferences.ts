/**
 * 本机偏好（按账号分 key，不同步服务器）。
 * - theme: 浅色 / 深色 / 跟随系统
 * - primary: 5 个预设主色（通过 CSS 变量覆盖，不写死组件颜色）
 * - fontScale: A/B/C 三档字号
 * - density: 标准 / 紧凑
 * - sidebarCollapsed: 分类面板默认收起
 * - hiddenColumns: 题库表格要隐藏的列
 */
export type ThemeMode = 'light' | 'dark' | 'system'
export type FontScale = 'a' | 'b' | 'c'
export type Density = 'comfortable' | 'compact'
export type PrimaryKey = 'indigo' | 'blue' | 'teal' | 'green' | 'purple'

export interface Preferences {
  theme: ThemeMode
  primary: PrimaryKey
  fontScale: FontScale
  density: Density
  sidebarCollapsed: boolean
  hiddenColumns: string[]
}

export const PRIMARY_PALETTES: Record<PrimaryKey, { label: string; primary: string; hover: string; light: string }> = {
  indigo: { label: '靛蓝', primary: '#4f46e5', hover: '#4338ca', light: '#e0e7ff' },
  blue: { label: '海蓝', primary: '#2563eb', hover: '#1d4ed8', light: '#dbeafe' },
  teal: { label: '青绿', primary: '#0d9488', hover: '#0f766e', light: '#ccfbf1' },
  green: { label: '草绿', primary: '#16a34a', hover: '#15803d', light: '#dcfce7' },
  purple: { label: '紫罗兰', primary: '#9333ea', hover: '#7e22ce', light: '#f3e8ff' },
}

export const DEFAULT_PREFERENCES: Preferences = {
  theme: 'light',
  primary: 'indigo',
  fontScale: 'b',
  density: 'comfortable',
  sidebarCollapsed: false,
  hiddenColumns: [],
}

export const HIDEABLE_COLUMNS = [
  { key: 'difficulty', label: '难度' },
  { key: 'answer_status', label: '答案状态' },
  { key: 'tags', label: '标签' },
  { key: 'favorite', label: '收藏' },
] as const

const storageKey = (userId: number) => 'qbank:prefs:v1:' + (userId > 0 ? userId : 0)

function currentUserId(): number {
  try {
    const user = JSON.parse(localStorage.getItem('auth_user') || 'null')
    return user && Number.isSafeInteger(user.id) && user.id > 0 ? user.id : 0
  } catch { return 0 }
}

export function readPreferences(userId = currentUserId()): Preferences {
  try {
    const raw = localStorage.getItem(storageKey(userId))
    if (!raw) return { ...DEFAULT_PREFERENCES }
    const value = JSON.parse(raw) as Partial<Preferences>
    return normalize(value)
  } catch { return { ...DEFAULT_PREFERENCES } }
}

function normalize(value: Partial<Preferences>): Preferences {
  const theme = ['light', 'dark', 'system'].includes(String(value.theme)) ? value.theme as ThemeMode : 'light'
  const primary = Object.prototype.hasOwnProperty.call(PRIMARY_PALETTES, String(value.primary))
    ? value.primary as PrimaryKey : 'indigo'
  const fontScale = ['a', 'b', 'c'].includes(String(value.fontScale)) ? value.fontScale as FontScale : 'b'
  const density = value.density === 'compact' ? 'compact' : 'comfortable'
  const hidden = Array.isArray(value.hiddenColumns)
    ? value.hiddenColumns.filter(key => HIDEABLE_COLUMNS.some(column => column.key === key)).slice(0, HIDEABLE_COLUMNS.length)
    : []
  return { theme, primary, fontScale, density, sidebarCollapsed: Boolean(value.sidebarCollapsed), hiddenColumns: hidden }
}

export function savePreferences(prefs: Preferences, userId = currentUserId()): void {
  try { localStorage.setItem(storageKey(userId), JSON.stringify(normalize(prefs))) } catch { /* 存储不可用时仅本页生效 */ }
}

export function resolveTheme(mode: ThemeMode): 'light' | 'dark' {
  if (mode !== 'system') return mode
  try { return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light' } catch { return 'light' }
}

/** 把偏好写到 <html>：主题、字号档、密度、主色变量。A4 卷面与打印样式不参与。 */
export function applyPreferences(prefs: Preferences): void {
  const root = document.documentElement
  root.dataset.theme = resolveTheme(prefs.theme)
  root.dataset.fontScale = prefs.fontScale
  root.dataset.density = prefs.density
  const palette = PRIMARY_PALETTES[prefs.primary] || PRIMARY_PALETTES.indigo
  root.style.setProperty('--color-primary', palette.primary)
  root.style.setProperty('--color-primary-hover', palette.hover)
  root.style.setProperty('--color-primary-light', palette.light)
}

/** 启动时尽早调用，避免深色模式先闪一下白。 */
export function applyStoredPreferences(): Preferences {
  const prefs = readPreferences()
  applyPreferences(prefs)
  return prefs
}
