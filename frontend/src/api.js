const API_ROOT = '/api/v1'

let accessToken = null
let refreshInFlight = null

export function setAccessToken(token) {
  accessToken = token || null
}

export function getAccessToken() {
  return accessToken
}

function readCookie(name) {
  return document.cookie
    .split('; ')
    .find((part) => part.startsWith(`${name}=`))
    ?.slice(name.length + 1)
}

export class ApiError extends Error {
  constructor(message, { status, code, fields, requestId } = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.fields = fields || {}
    this.requestId = requestId
  }
}

async function refreshAccess() {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const csrf = readCookie('csrftoken')
      const headers = { Accept: 'application/json' }
      if (csrf) headers['X-CSRFToken'] = decodeURIComponent(csrf)
      const response = await fetch(`${API_ROOT}/auth/refresh/`, {
        method: 'POST', credentials: 'include', headers,
      })
      if (!response.ok) throw new Error('Session refresh failed.')
      const payload = await response.json()
      const token = payload?.data?.access_token
      if (!token) throw new Error('Session refresh returned no access token.')
      setAccessToken(token)
      return token
    })().finally(() => { refreshInFlight = null })
  }
  return refreshInFlight
}

export async function api(path, { method = 'GET', body, auth = true, headers = {} } = {}) {
  const hasBody = body !== undefined && !(body && typeof body === 'object' && !Array.isArray(body) && Object.keys(body).length === 0)
  const requestHeaders = { Accept: 'application/json', ...headers }
  if (hasBody) requestHeaders['Content-Type'] = 'application/json'
  if (auth && accessToken) requestHeaders.Authorization = `Bearer ${accessToken}`
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method.toUpperCase())) {
    const csrf = readCookie('csrftoken')
    if (csrf) requestHeaders['X-CSRFToken'] = decodeURIComponent(csrf)
  }

  const send = () => fetch(`${API_ROOT}${path}`, {
    method,
    credentials: 'include',
    headers: requestHeaders,
    ...(hasBody ? { body: JSON.stringify(body) } : {}),
  })
  let response
  try {
    response = await send()
    if (response.status === 401 && auth && path !== '/auth/refresh/') {
      try {
        requestHeaders.Authorization = `Bearer ${await refreshAccess()}`
        response = await send()
      } catch {
        setAccessToken(null)
        window.dispatchEvent(new Event('auth-expired'))
      }
      if (response.status === 401) {
        setAccessToken(null)
        window.dispatchEvent(new Event('auth-expired'))
      }
    }
  } catch {
    throw new ApiError('Can’t reach CholoShare right now. Check that the backend is running and try again.')
  }

  if (response.status === 204) return null
  let payload
  try {
    payload = await response.json()
  } catch {
    throw new ApiError(`The server returned an unexpected response (${response.status}).`, { status: response.status })
  }
  if (!response.ok) {
    const error = payload?.error || {}
    throw new ApiError(error.message || `Request failed (${response.status}).`, {
      status: response.status,
      code: error.code,
      fields: error.fields,
      requestId: error.request_id,
    })
  }
  const data = payload?.data ?? payload
  if (Array.isArray(data)) {
    Object.defineProperty(data, 'meta', { value: payload?.meta || {}, configurable: true })
  }
  return data
}

export async function apiAll(path, options = {}) {
  const separator = path.includes('?') ? '&' : '?'
  let cursor = null
  const rows = []
  do {
    const query = cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''
    const page = await api(`${path}${separator}limit=100${query}`, options)
    if (!Array.isArray(page)) return page
    rows.push(...page)
    cursor = page.meta?.next_cursor || null
  } while (cursor)
  return rows
}

export async function restoreSession() {
  try {
    const data = await api('/auth/refresh/', { method: 'POST', auth: false })
    setAccessToken(data?.access_token)
    if (!data?.access_token) return null
    return await api('/auth/me/')
  } catch {
    setAccessToken(null)
    return null
  }
}
