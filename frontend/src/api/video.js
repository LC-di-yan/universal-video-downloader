import http from './http.js'
import { runJob } from './jobs.js'

export const parseVideo = (url, opts) => runJob('/api/parse', { url }, opts)
export const downloadViaServer = (url, formatId, opts) => runJob('/api/download', { url, format_id: formatId }, opts)

export async function getDirectUrl(url, formatId, signal) {
  const res = await http.post('/api/direct-url', { url, format_id: formatId }, { signal })
  return res.data.data
}

export async function capabilities(signal) {
  const res = await http.get('/api/capabilities', { signal })
  return res.data.data
}
