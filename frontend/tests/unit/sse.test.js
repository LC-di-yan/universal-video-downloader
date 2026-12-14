import { describe, expect, it } from 'vitest'
import { consumeSSE } from '../../src/api/sse.js'
import { outline } from '../../src/components/analysis/outline.js'
import { localApiPath } from '../../src/api/http.js'
import { checkoutLocation } from '../../src/api/payment.js'

const encoder = new TextEncoder()
function stream(chunks) {
  return new ReadableStream({
    start(controller) {
      for (const part of chunks) controller.enqueue(typeof part === 'string' ? encoder.encode(part) : part)
      controller.close()
    },
  })
}

describe('SSE 协议', () => {
  it.each(['summary', 'answer', 'subtitle', 'quota'])('在每个字节断开时仍完整分派 %s', async event => {
    const bytes = encoder.encode('id: 3\r\nevent: ' + event + '\r\ndata: {"文本":\r\ndata: "中文"}\r\n\r\n'
      + ': heartbeat\r\n\r\nid: 4\nevent: done\ndata: [DONE]\n\n')
    const observed = []
    await consumeSSE(stream([...bytes].map(byte => Uint8Array.of(byte))), value => observed.push(value))
    expect(observed).toEqual([
      { id: '3', event, data: { 文本: '中文' } },
      { id: '4', event: 'done', data: null },
    ])
  })

  it('把错误帧视为终态，不等待 done', async () => {
    const frames = []
    await consumeSSE(stream(['event: ', 'error\ndata: {"message":"稍后再试"}\n\n']), msg => frames.push(msg))
    expect(frames).toHaveLength(1)
    expect(frames[0].event).toBe('error')
  })

  it('在正常 EOF 前缺少终态时报告中断', async () => {
    await expect(consumeSSE(stream(['event: summary\ndata: "未完成"\n\n']), () => {}))
      .rejects.toMatchObject({ code: 'STREAM_EOF' })
  })
})

it('把导图节点始终表示为转义后的纯文本', () => {
  const root = outline('# 标题\n## <b>文本</b>\n### 子节点\n其他 Markdown')
  expect(root.children[0].content).toBe('&lt;b&gt;文本&lt;/b&gt;')
  expect(root.children[0].children[0].content).toBe('子节点')
  expect(root.children).toHaveLength(1)
})

it('仅允许向后端 API 路径提交同源请求', () => {
  expect(localApiPath('/api/parse')).toBe('/api/parse')
  expect(() => localApiPath('/readme')).toThrow()
  expect(() => localApiPath('https://example.org/api/parse')).toThrow()
})

it('仅允许跳转到 Stripe Checkout', () => {
  expect(checkoutLocation('https://checkout.stripe.com/c/pay/cs_test_fixture')).toContain('checkout.stripe.com')
  expect(checkoutLocation('https://billing.example.org/c/pay/cs_test_fixture')).toBeNull()
})
