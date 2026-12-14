import axios from 'axios'

export class ApiError extends Error {
  constructor(message, { status = 0, code = 'NETWORK', requestId, retryAfter = 0 } = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.requestId = requestId
    this.retryAfter = retryAfter
  }
}

let unauthorized = () => {}
export function onUnauthorized(handler) {
  unauthorized = handler
  return () => { if (unauthorized === handler) unauthorized = () => {} }
}

export function csrfToken() {
  const cookie = globalThis.document?.cookie?.split('; ').find(x => x.startsWith('vid_csrf='))
  return cookie ? cookie.slice('vid_csrf='.length) : ''
}

export function localApiPath(path) {
  if (typeof path !== 'string' || !path.startsWith('/api/') || path.includes('\\')) {
    throw new ApiError('无效的本地服务地址', { code: 'API_PATH' })
  }
  const url = new URL(path, 'https://api.local')
  if (url.origin !== 'https://api.local' || !url.pathname.startsWith('/api/')) {
    throw new ApiError('无效的本地服务地址', { code: 'API_PATH' })
  }
  return url.pathname + url.search
}

export function errorFrom(data, status, getHeader = () => null) {
  const message = [data?.message, data?.detail, data?.detail?.error].find(x => typeof x === 'string')
  return new ApiError(message || (status ? '服务请求未能完成' : '连接已中断，请稍后重试'), {
    status, code: data?.code || (status ? 'HTTP_' + status : 'NETWORK'),
    requestId: data?.request_id || getHeader('x-request-id'),
    retryAfter: Number(getHeader('retry-after')) || 0,
  })
}

const client = axios.create({ timeout: 18000 })
client.interceptors.request.use(config => {
  config.url = localApiPath(config.url)
  const csrf = csrfToken()
  if (csrf && !['get', 'head', 'options'].includes(config.method)) {
    config.headers.set('X-CSRF-Token', csrf)
  }
  return config
})
client.interceptors.response.use(
  res => res,
  async err => {
    if (axios.isCancel(err) || err instanceof ApiError) throw err
    let data = err.response?.data
    if (data instanceof Blob && data.type.includes('application/json')) {
      try { data = JSON.parse(await data.text()) } catch { data = null }
    }
    const status = err.response?.status || 0
    if (status === 401 && !err.config?.silentAuth) unauthorized()
    throw errorFrom(data, status, name => err.response?.headers?.[name])
  },
)
export default client

export async function checkStream(response) {
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    if (response.status === 401) unauthorized()
    throw errorFrom(data, response.status, name => response.headers.get(name))
  }
  if (!response.body || !(response.headers.get('content-type') || '').toLowerCase().startsWith('text/event-stream')) {
    throw new ApiError('服务器未返回有效的事件流', { code: 'STREAM_CONTENT_TYPE' })
  }
}
