import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { gzipSync } from 'node:zlib'

const dist = new URL('../dist/', import.meta.url)
const manifest = JSON.parse(readFileSync(new URL('.vite/manifest.json', dist), 'utf8'))
const initial = new Set()
const collect = name => {
  if (initial.has(name)) return
  assert.ok(manifest[name], '缺少构建入口 ' + name)
  initial.add(name)
  manifest[name].imports?.forEach(collect)
}
collect('index.html')
const files = new Set(Array.from(initial, name => [manifest[name].file, ...(manifest[name].css || [])]).flat())
const weights = [...files].map(file => [file, gzipSync(readFileSync(new URL(file, dist))).length])
const size = weights.reduce((sum, [, bytes]) => sum + bytes, 0)
const summary = Object.keys(manifest).find(x => x.endsWith('/VideoSummary.vue'))
const diagram = Object.keys(manifest).find(x => x.endsWith('/MindmapPanel.vue'))
assert.ok(summary && !initial.has(summary), '总结组件必须在首屏外')
assert.ok(diagram && !initial.has(diagram), '导图组件必须在首屏外')
const library = Object.keys(manifest).find(x => /markmap/.test(x))
assert.ok(library && !initial.has(library), '导图库必须在首屏外')
for (const [file, bytes] of weights) console.log(file + ' gzip ' + (bytes / 1024).toFixed(1) + ' KiB')
console.log('首屏入口静态 JS/CSS 合计 gzip：' + (size / 1024).toFixed(1) + ' KiB')
assert.ok(size <= 140 * 1024, '首屏静态资源 gzip 超出 140 KiB 的预算')
