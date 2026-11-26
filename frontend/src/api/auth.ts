import apiClient, { type ApiResponse } from './client'

export interface LoginResponse {
  token: { access_token: string; token_type: string; expires_in: number }
  user: { id: number; username: string; role: string; created_at: string }
}

export function loginAccount(username: string, password: string, signal: AbortSignal, shouldReportError: () => boolean) {
  return apiClient.post<ApiResponse<LoginResponse>>('/v1/auth/login', { username, password },
    { authMode: 'public', signal, shouldReportError })
}
