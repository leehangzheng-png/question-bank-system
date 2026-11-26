/** Only known protected in-app destinations can be restored after signing in. */
export function loginReturnPath(value: unknown): string {
  if (typeof value !== 'string' || /[\\\u0000-\u001f\u007f]/.test(value)) return '/questions'
  const pathname = value.split(/[?#]/, 1)[0]
  return /^(?:\/|\/(?:questions|stats|papers|practice)\/?$)$/.test(pathname || '') ? value : '/questions'
}
