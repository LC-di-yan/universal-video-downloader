<template>
  <div class="space-y-3 text-sm text-gray-700">
    <p v-if="!transcript">完成字幕提取后，可以在这里浏览时间轴。</p>
    <template v-else>
      <p class="text-xs text-gray-500">共 {{ transcript.segment_count }} 条 · {{ transcript.language || '语言未知' }}
        · {{ transcript.subtitle_type === 'asr' ? '语音转写' : '平台字幕' }}
      </p>
      <ol class="max-h-96 space-y-2 overflow-y-auto">
        <li v-for="(item, i) in items" :key="i" class="flex gap-3 rounded-lg bg-slate-50 px-3 py-2">
          <span class="whitespace-nowrap font-mono text-xs text-blue-800">{{ stamp(item.start) }}–{{ stamp(item.end) }}</span>
          <span>{{ item.text }}</span>
        </li>
      </ol>
      <button v-if="more" :disabled="busy" class="text-blue-700 underline disabled:text-gray-500" @click="$emit('more')">
        {{ busy ? '正在加载…' : '加载更多字幕' }}
      </button>
    </template>
  </div>
</template>

<script setup>
defineProps({ transcript: Object, items: Array, more: Boolean, busy: Boolean })
defineEmits(['more'])

function stamp(raw) {
  const value = Math.max(0, Number(raw) || 0)
  const seconds = Math.floor(value)
  const two = n => String(n).padStart(2, '0')
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60].map(two).join(':')
    + '.' + String(Math.round((value - seconds) * 1000)).padStart(3, '0')
}
</script>
