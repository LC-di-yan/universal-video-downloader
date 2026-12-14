import http from './http.js'

async function authenticate(path, email, password) {
  const res = await http.post(path, { email, password, session_mode: 'cookie' }, { silentAuth: true })
  return res.data.data.user
}

export const login = (email, password) => authenticate('/api/auth/login', email, password)
export const register = (email, password) => authenticate('/api/auth/register', email, password)

export async function fetchMe({ signal, silentAuth = false } = {}) {
  const res = await http.get('/api/auth/me', { signal, silentAuth })
  return res.data.data
}

export async function logout() {
  await http.post('/api/auth/logout', {})
}
