<template>
  <div class="space-y-3">
    <p v-if="!ready" class="text-sm text-gray-600">先分析视频并取得字幕，再针对该视频提问。</p>
    <form v-else class="flex gap-2" @submit.prevent="$emit('ask')">
      <label for="video-question" class="sr-only">关于视频的问题</label>
      <input id="video-question" :value="question" maxlength="500" placeholder="输入关于视频的问题…"
        class="min-w-0 flex-1 rounded-xl border border-gray-200 px-3 py-2 text-sm focus:ring-2 focus:ring-blue-500"
        @input="$emit('update:question', $event.target.value)" />
      <button type="submit" :disabled="busy || !question.trim()"
        class="rounded-xl bg-blue-700 px-4 py-2 text-sm font-medium text-white disabled:bg-slate-400">
        {{ busy ? '回答中…' : '提问' }}
      </button>
      <button v-if="busy" type="button" class="text-sm text-blue-700 underline" @click="$emit('cancel')">取消</button>
    </form>
    <p v-if="error" role="alert" class="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{{ error.message }}</p>
    <MarkdownText :content="answer" />
  </div>
</template>

<script setup>
import MarkdownText from './MarkdownText.vue'
defineProps({
  ready: Boolean, busy: Boolean, question: { type: String, default: '' },
  answer: { type: String, default: '' }, error: { type: Object, default: null },
})
defineEmits(['update:question', 'ask', 'cancel'])
</script>
