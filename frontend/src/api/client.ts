import axios from 'axios'
import { ElMessage } from 'element-plus'
import { expireAuthSession, readAuthIdentity, type AuthIdentity } from '../utils/authSession'
import { apiErrorMessage } from '../utils/apiErrorMessage'

declare module 'axios' {
  interface AxiosRequestConfig {
    /** Public share/login challenges must not invalidate an account session. */
    authMode?: 'session' | 'public'
    /** Captured by the request interceptor, never supplied by API callers. */
    authIdentity?: AuthIdentity
    /** Recheck ownership against the identity whose token will be attached. */
    canSendForSession?: (identity: AuthIdentity) => boolean
    /** Expected status errors during background resource cleanup. */
    ignoreErrorStatuses?: number[]
    /** Suppress stale operation messages while still handling authentication failures. */
    shouldReportError?: () => boolean
  }
}

/** API 统一响应包装 */
export interface ApiResponse<T> {
  code: number
  msg: string
  data: T
  request_id?: string
}

/** 分页数据 */
export interface PaginatedData<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

const apiClient = axios.create({
  baseURL: '/api',
  timeout: 120000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Request interceptor: attach auth token
apiClient.interceptors.request.use((config) => {
  config.authIdentity = config.authMode === 'public' ? undefined : readAuthIdentity()
  if (config.canSendForSession && (!config.authIdentity || !config.canSendForSession(config.authIdentity))) {
    throw new axios.CanceledError('登录会话已变化，已取消请求')
  }
  if (config.authIdentity?.token) config.headers.Authorization = `Bearer ${config.authIdentity.token}`
  else config.headers.delete('Authorization')
  return config
})

// Response interceptor: unwrap {code, msg, data} wrapper
apiClient.interceptors.response.use(
  (response) => {
    if (response.config.responseType === 'blob') {
      return response
    }
    const data = response.data
    if (data !== undefined && data.code !== undefined && data.code !== 0) {
      const message = apiErrorMessage(data, response.headers['x-request-id'], '请求失败')
      if (response.config.shouldReportError?.() !== false) ElMessage.error(message)
      return Promise.reject(new Error(message))
    }
    return response
  },
  async (error) => {
    if (axios.isCancel(error)) return Promise.reject(error)
    let body = error.response?.data
    if (body instanceof Blob) {
      try { body = JSON.parse(await body.text()) }
      catch { body = undefined }
    }
    const fallback = error.response?.status ? `请求失败（HTTP ${error.response.status}）`
      : ['ECONNABORTED', 'ETIMEDOUT'].includes(error.code) ? '请求超时，请稍后重试'
      : error.code === 'ERR_NETWORK' ? '网络连接失败，请检查连接后重试' : error.message || '网络错误'
    const msg = apiErrorMessage(body, error.response?.headers?.['x-request-id'], fallback)
    error.message = msg
    if (error.response?.status === 401 && error.config?.authMode !== 'public') {
      // Check after asynchronous Blob decoding too: a new login may have happened.
      // Only the first rejection belonging to the current session expires it.
      if (expireAuthSession(error.config?.authIdentity)) ElMessage.error(msg)
    } else if (error.config?.shouldReportError?.() !== false
        && !error.config?.ignoreErrorStatuses?.includes(error.response?.status)) ElMessage.error(msg)
    return Promise.reject(error)
  }
)

export default apiClient
