import { clearPendingExportTasks, getAuthUserId } from './exportTaskStorage'

export interface AuthIdentity { token: string | null; session: string | null }

export function readAuthIdentity(): AuthIdentity {
  return { token: localStorage.getItem('auth_token'), session: localStorage.getItem('auth_session') }
}

export function isCurrentAuthIdentity(identity: AuthIdentity, current = readAuthIdentity()): boolean {
  return identity.token === current.token && identity.session === current.session
}

export function establishAuthSession(token: string, user: { id: number; username: string; role: string }) {
  // getRandomValues also works on ordinary HTTP deployments; UUID equality is
  // independent of JWTs that may be identical for two logins in the same second.
  const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
  localStorage.setItem('auth_user', JSON.stringify(user))
  localStorage.setItem('auth_token', token)
  localStorage.setItem('auth_session', nonce)
  window.dispatchEvent(new Event('auth-session-changed'))
}

export function clearAuthSession() {
  clearPendingExportTasks(getAuthUserId())
  localStorage.removeItem('auth_token')
  localStorage.removeItem('auth_user')
  localStorage.removeItem('auth_session')
  window.dispatchEvent(new Event('auth-session-changed'))
  window.dispatchEvent(new Event('auth-cleared'))
}

export function expireAuthSession(identity: AuthIdentity | undefined): boolean {
  if (!identity?.token || !isCurrentAuthIdentity(identity)) return false
  clearAuthSession()
  window.dispatchEvent(new Event('auth-expired'))
  return true
}
