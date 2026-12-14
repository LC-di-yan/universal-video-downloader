import { onUnmounted, ref, shallowRef, watch } from 'vue'
import { chatWithVideo, getQuota, getTranscriptPage, summarizeVideo } from '../api/summarize.js'

export function useSummary(props, emit) {
  const summary = ref('')
  const mindmap = ref('')
  const subtitle = shallowRef(null)
  const page = shallowRef([])
  const nextOffset = ref(null)
  const quota = ref(null)
  const question = ref('')
  const answer = ref('')
  const error = ref(null)
  const chatError = ref(null)
  const notice = ref('')
  const status = ref('idle')
  const stage = ref(null)
  const chatting = ref(false)
  const paging = ref(false)
  let summaryTask, chatTask, quotaTask, pageTask

  function abortAll() {
    for (const task of [summaryTask, chatTask, quotaTask, pageTask]) task?.abort()
    summaryTask = chatTask = quotaTask = pageTask = null
  }

  async function refreshQuota() {
    if (!props.user) return
    quotaTask?.abort()
    const task = new AbortController()
    quotaTask = task
    try {
      const result = await getQuota(task.signal)
      if (!task.signal.aborted) quota.value = result
    } catch { /* optional UI hint; the server enforces the quota */ }
  }

  function reset() {
    abortAll()
    summary.value = mindmap.value = question.value = answer.value = notice.value = ''
    subtitle.value = error.value = chatError.value = quota.value = stage.value = null
    page.value = []
    nextOffset.value = null
    status.value = 'idle'
    chatting.value = false
    paging.value = false
    void refreshQuota()
  }

  watch(() => [props.videoUrl, props.user?.id], reset, { immediate: true })
  onUnmounted(abortAll)

  function applySubtitle(data) {
    subtitle.value = data
    page.value = data?.segments || []
    nextOffset.value = data?.has_more ? page.value.length : null
  }

  async function start({ language, allowAsr }) {
    if (!props.user) { emit('need-login'); return }
    if (status.value === 'running' || !props.feature.ai || !props.videoUrl) return
    reset()
    const task = new AbortController()
    summaryTask = task
    status.value = 'running'
    stage.value = { stage: 'queued' }
    try {
      const result = await summarizeVideo(props.videoUrl, language, allowAsr, {
        signal: task.signal,
        onEvent({ event, data }) {
          if (task.signal.aborted) return
          if (event === 'progress') stage.value = data
          if (event === 'subtitle') applySubtitle(data)
          if (event === 'summary') summary.value += data
          if (event === 'mindmap') mindmap.value = data.markdown
          if (event === 'quota') quota.value = data
          if (event === 'notice') notice.value = data.message
        },
      })
      if (!task.signal.aborted) {
        summary.value = result?.summary || summary.value
        mindmap.value = result?.mindmap || mindmap.value
        if (!subtitle.value && result?.subtitle) applySubtitle(result.subtitle)
        quota.value = result?.quota || quota.value
        status.value = 'ready'
      }
    } catch (err) {
      if (!task.signal.aborted) {
        error.value = err
        status.value = 'error'
      }
    } finally {
      if (summaryTask === task && status.value === 'running') status.value = 'idle'
      if (summaryTask === task) void refreshQuota()
    }
  }

  async function ask(language) {
    if (!props.user) { emit('need-login'); return }
    const text = question.value.trim()
    const id = subtitle.value?.transcript_id
    if (!text || chatting.value || !id) return
    const task = new AbortController()
    chatTask = task
    chatting.value = true
    answer.value = ''
    chatError.value = null
    try {
      const result = await chatWithVideo(id, text, language, { signal: task.signal, onEvent({ event, data }) {
        if (task.signal.aborted) return
        if (event === 'answer') answer.value += data
        if (event === 'quota') quota.value = data
      } })
      if (!task.signal.aborted) answer.value = result?.answer || answer.value
    } catch (err) {
      if (!task.signal.aborted) chatError.value = err
    } finally {
      if (chatTask === task) {
        chatting.value = false
        void refreshQuota()
      }
    }
  }

  async function loadMore() {
    if (paging.value || nextOffset.value === null || !subtitle.value?.transcript_id) return
    const task = new AbortController()
    pageTask = task
    paging.value = true
    try {
      const result = await getTranscriptPage(subtitle.value.transcript_id, nextOffset.value, task.signal)
      if (!task.signal.aborted) {
        page.value = [...page.value, ...result.segments]
        nextOffset.value = result.next_offset
      }
    } catch (err) {
      if (!task.signal.aborted) notice.value = err.message
    } finally {
      if (pageTask === task) paging.value = false
    }
  }
  return {
    summary, mindmap, subtitle, page, nextOffset, quota, question, answer, error, chatError, notice,
    status, stage, chatting, paging, start, ask, loadMore,
    cancelSummary: () => summaryTask?.abort(),
    cancelChat: () => chatTask?.abort(),
  }
}
