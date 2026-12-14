import { ApiError, checkStream, errorFrom, localApiPath } from './http.js'

/** Event fields live across reads; only a blank line dispatches a complete frame. */
export async function consumeSSE(body, onEvent, { touch = () => {} } = {}) {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let line = '', cr = false, event = '', id, data = [], size = 0, terminal = false
  const writeLine = value => {
    if (value === '') {
      if (data.length) {
        const raw = data.join('\n')
        const kind = event || 'message'
        let parsed
        if (kind === 'done' && raw === '[DONE]') {
          terminal = true
          parsed = null
        } else {
          try { parsed = JSON.parse(raw) }
          catch { throw new ApiError('收到无效的流数据', { code: 'STREAM_INVALID' }) }
          terminal = kind === 'error'
        }
        onEvent({ event: kind, id, data: parsed })
      }
      event = ''
      data = []
      size = 0
      return
    }
    if (value[0] === ':') return
    const colon = value.indexOf(':')
    const key = colon < 0 ? value : value.slice(0, colon)
    const field = colon < 0 ? '' : value.slice(colon + 1).replace(/^ /, '')
    if (key === 'event') event = field
    if (key === 'id' && !field.includes('\0')) id = field
    if (key === 'data') {
      size += field.length + 1
      if (size > 1_000_000) throw new ApiError('收到超长的流数据', { code: 'STREAM_TOO_LARGE' })
      data.push(field)
    }
  }
  const feed = text => {
    for (const char of text) {
      if (cr) {
        cr = false
        if (char === '\n') continue
      }
      if (char === '\n' || char === '\r') {
        writeLine(line)
        line = ''
        cr = char === '\r'
        if (terminal) return
      } else {
        line += char
        if (line.length > 1_000_000) throw new ApiError('收到超长的流数据', { code: 'STREAM_TOO_LARGE' })
      }
    }
  }
  try {
    while (!terminal) {
      const { done, value } = await reader.read()
      if (done) {
        feed(decoder.decode())
        break
      }
      touch()
      feed(decoder.decode(value, { stream: true }))
    }
    if (!terminal) throw new ApiError('事件流提前中断', { code: 'STREAM_EOF' })
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export function pause(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason)
    const id = setTimeout(() => {
      signal?.removeEventListener('abort', cancelled)
      resolve()
    }, ms)
    function cancelled() {
      clearTimeout(id)
      reject(signal.reason)
    }
    signal?.addEventListener('abort', cancelled, { once: true })
  })
}

export async function followEvents(jobId, onEvent, signal) {
  let after = 0
  for (let attempt = 0; attempt < 4; attempt++) {
    signal?.throwIfAborted()
    const local = new AbortController()
    const stop = () => local.abort(signal.reason)
    signal?.addEventListener('abort', stop, { once: true })
    let timer, lastError
    const touch = () => {
      clearTimeout(timer)
      timer = setTimeout(() => local.abort(new ApiError('任务连接暂时中断', { code: 'STREAM_TIMEOUT' })), 28000)
    }
    try {
      touch()
      const response = await fetch(localApiPath('/api/jobs/' + encodeURIComponent(jobId) + '/events?after=' + after), {
        method: 'GET', credentials: 'same-origin', signal: local.signal, headers: { Accept: 'text/event-stream' },
      })
      await checkStream(response)
      await consumeSSE(response.body, frame => {
        const next = Number(frame.id)
        if (Number.isInteger(next) && next > 0 && next <= after) return
        if (Number.isInteger(next) && next > 0) after = next
        if (frame.event === 'error') throw errorFrom(frame.data, 0)
        onEvent?.(frame)
      }, { touch })
      return
    } catch (err) {
      if (signal?.aborted) throw signal.reason
      lastError = local.signal.reason || err
      if (attempt === 3 || !(
        ['STREAM_EOF', 'STREAM_TIMEOUT', 'STREAMS_BUSY', 'NETWORK'].includes(lastError.code) || lastError instanceof TypeError
      )) throw lastError
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', stop)
    }
    await pause(Math.max(300 * (attempt + 1), (lastError.retryAfter || 0) * 1000), signal)
  }
}
