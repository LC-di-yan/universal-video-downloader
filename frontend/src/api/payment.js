import http from './http.js'

export async function createCheckoutSession(planType, key) {
  const res = await http.post('/api/payment/create-checkout', { plan_type: planType }, {
    headers: { 'Idempotency-Key': key },
  })
  return res.data.data
}

export async function fetchOrder(orderNo, signal) {
  const res = await http.get('/api/payment/orders/' + encodeURIComponent(orderNo), { signal })
  return res.data.data
}

export function checkoutLocation(value) {
  try {
    const url = new URL(value)
    if (url.origin === 'https://checkout.stripe.com' && !url.username && !url.password &&
        (url.pathname.startsWith('/c/pay/') || url.pathname.startsWith('/pay/'))) {
      return url.href
    }
  } catch { /* no trusted checkout URL */ }
  return null
}
