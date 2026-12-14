import http from './http.js'
import { runJob } from './jobs.js'

export const summarizeVideo = (url, language, allowAsr, opts) =>
  runJob('/api/summarize', { url, language, allow_asr: allowAsr }, opts)
export const chatWithVideo = (transcriptId, question, language, opts) =>
  runJob('/api/chat', { transcript_id: transcriptId, question, language }, opts)

export async function getQuota(signal) {
  const res = await http.get('/api/quota', { signal })
  return res.data.data
}

export async function getTranscriptPage(id, offset, signal) {
  const res = await http.get('/api/transcripts/' + encodeURIComponent(id), { params: { offset }, signal })
  return res.data.data
}
