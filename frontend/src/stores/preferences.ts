import { defineStore } from 'pinia'
import { ref } from 'vue'
import { getAuthUserId } from '@/utils/exportTaskStorage'
import {
  applyPreferences,
  DEFAULT_PREFERENCES,
  readPreferences,
  savePreferences,
  type Preferences,
} from '@/utils/preferences'

/**
 * 本机偏好：按账号存 localStorage，改动即时生效（无"保存"按钮）。
 * 主题/字号/密度/主色都通过 <html> 上的 data 属性和 CSS 变量驱动。
 */
export const usePreferencesStore = defineStore('preferences', () => {
  const userId = ref(getAuthUserId())
  const prefs = ref<Preferences>(readPreferences(userId.value))

  if (typeof window !== 'undefined' && window.matchMedia) {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener('change', () => {
      if (prefs.value.theme === 'system') applyPreferences(prefs.value)
    })
  }

  /** 登录用户变化（或从别的页回来）时重读本账号偏好。 */
  function reload() {
    userId.value = getAuthUserId()
    prefs.value = readPreferences(userId.value)
    applyPreferences(prefs.value)
  }

  function update(patch: Partial<Preferences>) {
    prefs.value = { ...prefs.value, ...patch }
    savePreferences(prefs.value, userId.value)
    applyPreferences(prefs.value)
  }

  function reset() {
    prefs.value = { ...DEFAULT_PREFERENCES, hiddenColumns: [] }
    savePreferences(prefs.value, userId.value)
    applyPreferences(prefs.value)
  }

  return { userId, prefs, reload, update, reset }
})
