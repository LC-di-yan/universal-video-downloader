import http, { ApiError } from './http.js'
import { followEvents, pause } from './sse.js'

export function requestKey() {
  const buffer = crypto.getRandomValues(new Uint8Array(24))
  return Array.from(buffer, byte => byte.toString(16).padStart(2, '0')).join('')
}

export async function runJob(route, data, { onEvent, signal, key = requestKey() } = {}) {
  signal?.throwIfAborted()
  // Keep the create request alive so we can cancel the server task if the view closes before the ID arrives.
  let res
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      res = await http.post(route, { ...data, background: true }, { headers: { 'Idempotency-Key': key } })
      break
    } catch (err) {
      if (attempt || signal?.aborted || err.code !== 'NETWORK') throw err
      await pause(400, signal)
    }
  }
  const id = res.data.data.job_id
  if (!/^[0-9a-f]{40}$/.test(id)) throw new ApiError('服务器返回了无效的任务标识', { code: 'JOB_INVALID' })
  const job = '/api/jobs/' + id
  const cancel = () => http.delete(job, { silentAuth: true }).catch(() => {})
  if (signal?.aborted) {
    await cancel()
    throw signal.reason
  }
  signal?.addEventListener('abort', cancel, { once: true })
  try {
    try {
      await followEvents(id, onEvent, signal)
    } catch (err) {
      if (err.code !== 'EVENTS_EXPIRED') throw err
    }
    // A slow client can lose old retained events. Retrieve the final authoritative result instead of resubmitting.
    for (let attempt = 0; attempt < 30; attempt++) {
      const end = (await http.get(job, { signal })).data.data
      if (end.status === 'succeeded') return end.result
      if (end.error) throw new ApiError(end.error.message, { code: end.error.code })
      await pause(2000, signal)
    }
    throw new ApiError('任务仍在后台运行，请稍后重试', { code: 'JOB_RESULT_PENDING' })
  } finally {
    signal?.removeEventListener('abort', cancel)
  }
}
