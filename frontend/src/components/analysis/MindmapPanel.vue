<template>
  <div class="space-y-2">
    <p v-if="!markdown" class="text-sm text-gray-600">导图会在摘要完成后生成。</p>
    <p v-else-if="failed" role="status" class="text-sm text-amber-700">导图暂不可用，下面是原始文字。</p>
    <pre v-if="failed" class="whitespace-pre-wrap text-sm">{{ markdown }}</pre>
    <svg v-else-if="markdown" ref="target" aria-label="视频思维导图" role="img" class="h-96 w-full rounded-lg bg-slate-50" />
  </div>
</template>

<script setup>
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { outline } from './outline.js'

const props = defineProps({ markdown: { type: String, default: '' } })
const failed = ref(false)
const target = ref(null)
let generation = 0
let map
function stop() {
  generation++
  map?.destroy()
  map = null
}
watch(() => props.markdown, async value => {
  stop()
  const own = generation
  failed.value = false
  if (!value) return
  try {
    await nextTick()
    const { Markmap } = await import('markmap-view')
    if (own !== generation || !target.value) return
    const root = outline(value)
    if (!root) throw new Error('未生成导图标题')
    map = Markmap.create(target.value, { zoom: true, pan: true, maxWidth: 270 }, root)
  } catch {
    if (own === generation) failed.value = true
  }
}, { immediate: true, flush: 'post' })
onUnmounted(stop)
</script>
