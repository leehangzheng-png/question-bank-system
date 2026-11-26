// UI hints only: the server validates the current database role on every write.
export type AuthRole = 'admin' | 'user' | 'editor'

export function getAuthRole(): AuthRole | null {
  try {
    const user: unknown = JSON.parse(localStorage.getItem('auth_user') || 'null')
    if (typeof user !== 'object' || user === null || Array.isArray(user)) return null
    const role = (user as Record<string, unknown>).role
    return role === 'admin' || role === 'user' || role === 'editor' ? role : null
  } catch { return null }
}

export function isBankAdmin(): boolean {
  return getAuthRole() === 'admin'
}
