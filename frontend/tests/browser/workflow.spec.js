import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'

async function register(page, name) {
  await page.goto('/')
  await page.getByRole('button', { name: '注册', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('邮箱')).toBeFocused()
  await dialog.getByLabel('邮箱').fill(name + '@example.test')
  await dialog.getByLabel('密码').fill('A browser fixture password')
  await dialog.getByRole('button', { name: '注册', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('button', { name: '退出', exact: true })).toBeVisible()
}

test('登录、解析、按需分析、导图和原生下载', async ({ page, context }) => {
  await register(page, 'workflow')
  expect((await context.cookies()).find(x => x.name === 'vid_session').httpOnly).toBe(true)
  const input = page.getByRole('textbox', { name: '视频链接或分享文本' })
  await input.fill('https://www.youtube.com/watch?v=fixture')
  await input.press('Enter')
  await expect(page.getByText('浏览器验收视频', { exact: true })).toBeVisible()
  await expect(page.getByTestId('quota')).toContainText('今日剩余 3 / 3 次')
  await page.getByRole('button', { name: '开始 AI 分析' }).click()
  await expect(page.getByText('这是本地模拟摘要。', { exact: true })).toBeVisible()
  await expect(page.locator('#analysis-panel img')).toHaveCount(0)
  await expect(page.getByTestId('quota')).toContainText('今日剩余 2 / 3 次')
  await page.getByRole('tab', { name: '思维导图' }).click()
  await expect(page.getByRole('img', { name: '视频思维导图' })).toBeVisible()
  await expect(page.getByText('核心内容', { exact: true })).toBeVisible()
  await page.getByRole('tab', { name: '字幕', exact: true }).click()
  await expect(page.getByText('00:00:01.250–00:00:02.000')).toBeVisible()
  await page.getByRole('tab', { name: 'AI 问答' }).click()
  await page.getByRole('textbox', { name: '关于视频的问题' }).fill('视频提到了什么？')
  await page.getByRole('button', { name: '提问', exact: true }).click()
  await expect(page.getByText('回答：视频提到了示例字幕。')).toBeVisible()
  const event = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载视频', exact: true }).click()
  const download = await event
  expect(download.suggestedFilename()).toBe('浏览器验收视频.mp4')
  expect(await readFile(await download.path(), 'utf8')).toBe('browser fixture media')
  await page.getByRole('button', { name: '退出', exact: true }).click()
  await expect(page.getByRole('button', { name: '登录', exact: true })).toBeVisible()
})

test('仅在服务端确认后展示会员状态', async ({ page, request }) => {
  await register(page, 'purchase')
  let foundOrder
  const seenOrder = new Promise(resolve => { foundOrder = resolve })
  await page.route('https://checkout.stripe.com/c/pay/**', route => {
    const orderNo = new URL(route.request().url()).pathname.split('cs_test_')[1]
    foundOrder(orderNo)
    return route.fulfill({
      status: 302, headers: { Location: 'http://127.0.0.1:5179/?payment=success&order_no=' + orderNo }, body: '',
    })
  })
  await page.locator('header').getByRole('button', { name: '开通 VIP' }).click()
  const orderNo = await seenOrder
  await expect(page.getByText('正在核对订单，付款结果以 Stripe 确认为准。')).toBeVisible()
  expect((await request.post('http://127.0.0.1:8190/fixture/paid/' + orderNo)).ok()).toBe(true)
  await expect(page.getByText('支付已确认，会员权益已更新。')).toBeVisible()
  await expect(page.locator('header').getByText('VIP', { exact: true })).toBeVisible()
})

test('移动端首页和解析结果没有横向溢出', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  const pageWidth = () => page.evaluate(() => document.documentElement.scrollWidth)
  await expect.poll(pageWidth).toBeLessThanOrEqual(390)
  const input = page.getByRole('textbox', { name: '视频链接或分享文本' })
  await input.fill('https://www.youtube.com/watch?v=fixture')
  await input.press('Enter')
  await expect(page.getByText('浏览器验收视频', { exact: true })).toBeVisible()
  await expect.poll(pageWidth).toBeLessThanOrEqual(390)
})
