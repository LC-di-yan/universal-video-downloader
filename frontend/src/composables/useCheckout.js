import { onUnmounted, ref, watch } from 'vue'
import { checkoutLocation, createCheckoutSession, fetchOrder } from '../api/payment.js'
import { requestKey } from '../api/jobs.js'
import { pause } from '../api/sse.js'

const ORDER = /^SA[0-9a-f]{20,72}$/i

export function useCheckout(session, feature) {
  const saving = ref(false)
  const notice = ref('')
  const retryOrder = ref(null)
  let poll = null
  let key = null

  function storageName() {
    return 'vid_purchase_' + (session.user.value?.id || '')
  }
  function purchaseKey() {
    try { key ||= sessionStorage.getItem(storageName()) } catch { /* optional storage */ }
    key ||= requestKey()
    try { sessionStorage.setItem(storageName(), key) } catch { /* optional storage */ }
    return key
  }
  function finishPurchase() {
    try { sessionStorage.removeItem(storageName()) } catch { /* optional storage */ }
    key = null
  }
  watch(() => session.user.value?.id, (id, prior) => {
    if (!prior || id === prior) return
    poll?.abort()
    retryOrder.value = null
    notice.value = ''
    key = null
  })
  onUnmounted(() => poll?.abort())

  async function confirm(orderNo) {
    if (!session.user.value || !ORDER.test(orderNo)) return
    poll?.abort()
    const own = new AbortController()
    poll = own
    notice.value = '正在核对订单，付款结果以 Stripe 确认为准。'
    retryOrder.value = null
    try {
      for (let i = 0; i < 10; i++) {
        const order = await fetchOrder(orderNo, own.signal)
        if (own.signal.aborted) return
        if (order.status === 'paid') {
          finishPurchase()
          await session.refresh(own.signal)
          if (!own.signal.aborted) notice.value = '支付已确认，会员权益已更新。'
          return
        }
        if (['expired', 'refunded', 'payment_failed', 'creation_failed'].includes(order.status)) {
          finishPurchase()
          notice.value = '订单已结束：' + ({
            expired: '支付会话已过期', refunded: '已退款', payment_failed: '支付失败', creation_failed: '未能创建',
          })[order.status]
          return
        }
        await pause(2000, own.signal)
      }
      notice.value = '支付仍在确认中，可稍后再次查询。'
      retryOrder.value = orderNo
    } catch (err) {
      if (own.signal.aborted) return
      notice.value = err.message
      if (err.status !== 404 && err.status !== 401) retryOrder.value = orderNo
    }
  }

  async function open() {
    if (saving.value) return
    if (!session.user.value) { session.open(); return }
    if (!feature.value.payment) { notice.value = '支付服务暂未启用。'; return }
    saving.value = true
    notice.value = ''
    try {
      const checkout = await createCheckoutSession('monthly', purchaseKey())
      if (checkout.checkout_url) {
        const link = checkoutLocation(checkout.checkout_url)
        if (!link) throw new Error('支付服务返回了无效的跳转地址')
        window.location.assign(link)
      } else if (ORDER.test(checkout.order_no)) {
        await confirm(checkout.order_no)
      }
    } catch (err) {
      notice.value = err.message
    } finally {
      saving.value = false
    }
  }

  function checkReturn() {
    const url = new URL(window.location.href)
    const payment = url.searchParams.get('payment')
    const order = url.searchParams.get('order_no')
    if (!payment) return
    url.searchParams.delete('payment')
    url.searchParams.delete('order_no')
    window.history.replaceState({}, '', url.pathname + url.search + url.hash)
    if (payment === 'cancel') notice.value = '已退出付款页面，可以继续原订单。'
    if (payment === 'success' && order && ORDER.test(order)) {
      if (session.user.value) void confirm(order)
      else {
        notice.value = '登录原账号后可核对订单。'
        retryOrder.value = order
      }
    }
  }
  return { saving, notice, retryOrder, open, confirm, checkReturn }
}
