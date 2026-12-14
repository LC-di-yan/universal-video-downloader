<template>
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="visible" class="fixed inset-0 z-[100] flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
        @click.self="close" @keydown.esc.prevent="close" @keydown.tab="trapFocus">
        <section ref="dialog" role="dialog" aria-modal="true" aria-labelledby="auth-title"
          class="relative w-full max-w-md rounded-2xl bg-white p-8 shadow-2xl">
          <button type="button" aria-label="关闭登录窗口" :disabled="busy"
            class="absolute right-4 top-4 rounded-lg p-1 text-lg text-gray-600" @click="close">×</button>
          <div class="mb-7 text-center">
            <div class="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-blue-700 font-bold text-white">V</div>
            <h2 id="auth-title" class="text-2xl font-bold text-gray-900">{{ mode === 'login' ? '欢迎回来' : '创建账号' }}</h2>
            <p class="mt-1 text-sm text-gray-500">登录后按需分析视频或开通会员</p>
          </div>
          <form class="space-y-4" @submit.prevent="submit">
            <label class="block text-sm font-medium text-slate-700" for="auth-email">邮箱</label>
            <input id="auth-email" ref="emailInput" v-model.trim="email" required type="email" autocomplete="username"
              maxlength="254" :disabled="busy" placeholder="name@example.com"
              class="w-full rounded-xl border border-gray-200 bg-gray-50 px-4 py-2.5 text-sm focus:ring-2 focus:ring-blue-500" />
            <label class="block text-sm font-medium text-slate-700" for="auth-password">密码</label>
            <input id="auth-password" v-model="password" required type="password"
              :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" :disabled="busy"
              :minlength="mode === 'register' ? 12 : undefined" maxlength="72"
              :placeholder="mode === 'register' ? '至少 12 个字符' : '输入你的密码'"
              class="w-full rounded-xl border border-gray-200 bg-gray-50 px-4 py-2.5 text-sm focus:ring-2 focus:ring-blue-500" />
            <p v-if="error" role="alert" class="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{{ error }}</p>
            <button type="submit" :disabled="busy"
              class="w-full rounded-xl bg-blue-700 py-3 text-sm font-medium text-white disabled:bg-slate-400">
              {{ busy ? '处理中…' : (mode === 'login' ? '登录' : '注册') }}
            </button>
          </form>
          <div class="mt-5 text-center text-sm text-gray-600">
            {{ mode === 'login' ? '还没有账号？' : '已有账号？' }}
            <button type="button" :disabled="busy" class="font-medium text-blue-700 underline" @click="switchMode">
              {{ mode === 'login' ? '去注册' : '去登录' }}
            </button>
          </div>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'
import { login, register } from '../api/auth.js'

const props = defineProps({ visible: Boolean, initialMode: { type: String, default: 'login' } })
const emit = defineEmits(['close', 'success'])
const mode = ref('login'), email = ref(''), password = ref(''), busy = ref(false), error = ref('')
const dialog = ref(null), emailInput = ref(null)
let before
watch(() => props.visible, async show => {
  if (show) {
    before = document.activeElement
    mode.value = props.initialMode
    email.value = password.value = error.value = ''
    await nextTick()
    emailInput.value?.focus()
  } else {
    password.value = ''
    before?.focus()
  }
})
function close() { if (!busy.value) emit('close') }
function switchMode() {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  error.value = password.value = ''
  emailInput.value?.focus()
}
function trapFocus(e) {
  const nodes = Array.from(dialog.value?.querySelectorAll('input:not(:disabled), button:not(:disabled)') || [])
  if (!nodes.length) { e.preventDefault(); return }
  if (e.shiftKey && document.activeElement === nodes[0]) {
    e.preventDefault()
    nodes.at(-1).focus()
  } else if (!e.shiftKey && document.activeElement === nodes.at(-1)) {
    e.preventDefault()
    nodes[0].focus()
  }
}
async function submit() {
  if (busy.value) return
  if (new TextEncoder().encode(password.value).length > 72) {
    error.value = '密码超出 72 字节（汉字占多个字节）。'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const account = await (mode.value === 'login' ? login : register)(email.value, password.value)
    emit('success', account)
    emit('close')
  } catch (err) {
    error.value = err.message
  } finally {
    busy.value = false
    password.value = ''
  }
}
</script>

<style scoped>
.modal-enter-active, .modal-leave-active { transition: opacity 0.2s ease; }
.modal-enter-from, .modal-leave-to { opacity: 0; }
</style>
