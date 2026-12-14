import { onUnmounted, ref } from 'vue'
import { fetchMe, logout as closeSession } from '../api/auth.js'
import { onUnauthorized } from '../api/http.js'

export function useSession() {
  const user = ref(null)
  const ready = ref(false)
  const modal = ref(false)
  const mode = ref('login')
  const message = ref('')
  let generation = 0

  function clear() {
    generation++
    user.value = null
  }
  function open(which = 'login') {
    mode.value = which
    modal.value = true
  }
  function authenticated(account) {
    generation++
    user.value = account
    message.value = ''
  }
  const unregister = onUnauthorized(() => {
    if (user.value) {
      clear()
      message.value = '会话已失效，请重新登录。'
      open()
    }
  })
  onUnmounted(unregister)

  async function refresh(signal) {
    const own = generation
    try {
      const account = await fetchMe({ signal })
      if (own === generation) user.value = account
      return account
    } catch (err) {
      if (err.status === 401 && own === generation) clear()
      return null
    } finally {
      ready.value = true
    }
  }

  async function signOut() {
    try {
      await closeSession()
      clear()
      message.value = ''
    } catch (err) {
      if (err.status === 401) clear()
      else message.value = '未能结束会话，请重试。'
    }
  }

  function clearLegacy() {
    try {
      localStorage.removeItem('auth_token')
      localStorage.removeItem('auth_user')
    } catch { /* disabled storage does not affect authentication */ }
  }
  return { user, ready, modal, mode, message, open, authenticated, refresh, signOut, clearLegacy }
}
