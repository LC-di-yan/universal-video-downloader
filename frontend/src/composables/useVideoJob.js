import { onUnmounted, ref, shallowRef, watch } from 'vue'
import { downloadViaServer, parseVideo } from '../api/video.js'

export function useVideoJob(user) {
  const data = shallowRef(null)
  const url = ref('')
  const loading = ref(false)
  const downloading = ref(false)
  const error = ref('')
  const stage = ref('')
  let parse, download

  function cancel() {
    parse?.abort()
    download?.abort()
  }
  onUnmounted(cancel)
  watch(() => user.value?.id || null, (id, prior) => { if (prior && prior !== id) cancel() })

  async function submit(value) {
    if (loading.value) return
    const task = new AbortController()
    parse = task
    download?.abort()
    loading.value = true
    error.value = ''
    stage.value = 'queued'
    data.value = null
    url.value = ''
    try {
      const video = await parseVideo(value, {
        signal: task.signal, onEvent: msg => { if (msg.event === 'progress') stage.value = msg.data.stage },
      })
      if (!task.signal.aborted && parse === task) {
        url.value = value
        data.value = video
      }
    } catch (err) {
      if (!task.signal.aborted && parse === task) error.value = err.message
    } finally {
      if (parse === task) loading.value = false
    }
  }

  async function save(formatId) {
    if (downloading.value || !url.value || !data.value?.formats?.some(x => x.format_id === formatId)) return
    const task = new AbortController()
    download = task
    downloading.value = true
    error.value = ''
    stage.value = 'queued'
    try {
      const result = await downloadViaServer(url.value, formatId, {
        signal: task.signal, onEvent: msg => { if (msg.event === 'progress') stage.value = msg.data.stage },
      })
      if (task.signal.aborted) return
      if (!/^\/api\/files\/[a-f0-9]{48}$/.test(result?.download_url)) {
        throw new Error('没有收到有效的下载文件')
      }
      const a = document.createElement('a')
      a.href = result.download_url
      a.download = result.filename || 'video'
      document.body.append(a)
      a.click()
      a.remove()
    } catch (err) {
      if (!task.signal.aborted && download === task) error.value = err.message
    } finally {
      if (download === task) downloading.value = false
    }
  }
  return { data, url, loading, downloading, error, stage, submit, save, cancel }
}
