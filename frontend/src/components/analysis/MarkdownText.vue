<template>
  <div v-if="html" class="prose prose-slate max-w-none text-sm" v-html="html"></div>
</template>

<script setup>
import { onUnmounted, ref, watch } from 'vue'
import DOMPurify from 'dompurify'
import { marked } from 'marked'

const props = defineProps({ content: { type: String, default: '' } })
const html = ref('')
let timer

function render() {
  timer = null
  html.value = DOMPurify.sanitize(marked.parse(props.content || ''), {
    ALLOWED_TAGS: ['h1', 'h2', 'h3', 'h4', 'h5', 'p', 'strong', 'em', 'del', 'pre', 'code',
      'blockquote', 'ul', 'ol', 'li', 'hr', 'br', 'a', 'table', 'tbody', 'thead', 'tr', 'th', 'td'],
    ALLOWED_ATTR: ['href', 'title'],
    ALLOWED_URI_REGEXP: /^(?:https:\/\/[a-z0-9.-]+(?=[:/?#]|$)|#[\w-]+$)/i,
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false,
  })
}

watch(() => props.content, value => {
  if (!value) {
    if (timer) clearTimeout(timer)
    timer = null
    html.value = ''
    return
  }
  if (!timer) timer = setTimeout(render, 65)
}, { immediate: true })
onUnmounted(() => clearTimeout(timer))
</script>
