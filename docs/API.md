# HTTP 与 SSE 接口

开发默认请求由 [本机前端](http://localhost:5173) 同源转发至后端；API 的直连本机地址为 [127.0.0.1:8000](http://127.0.0.1:8000)。生产使用站点的 HTTPS 来源。

## 约定

- JSON 请求使用 `Content-Type: application/json`。成功为 `{"success":true,"data":...}`（健康探针、Webhook 与二进制响应除外）。错误为 `{"code":"…","message":"…","detail":"…","request_id":"…"}`，部分 429/503 有 `Retry-After`（秒）。反向代理自身的错误可能不是 JSON。
- 默认认证：注册/登录不传 `session_mode` 时返回 Bearer JWT，调用方使用 `Authorization: Bearer …`；访问令牌默认 60 分钟。浏览器 SPA 传 `session_mode:"cookie"`，响应不回传令牌，使用 HttpOnly `vid_session`；非安全方法须在 `X-CSRF-Token` 中提交 `vid_csrf` Cookie 的值。外部客户端跨源访问只使用 Bearer，不启用跨源 Cookie。
- 相同登录用户或匿名会话可以查看其任务。匿名解析/下载通过 HttpOnly `vid_guest` Cookie 绑定任务；API 调用方要保留响应 Cookie。同一浏览器在 Cookie 登录后仍可完成原匿名媒体任务，但不能以该 Cookie 查看任何账号的任务。不要公开任务链接、文件地址或上游签名直链。

## 路由

| 方法 | 路径 | 认证 | 返回 |
|---|---|---|---|
| GET | `/api/health` | 无 | `{"status":"ok"}`，仅表示进程存活 |
| GET | `/api/ready` | 无 | 数据库迁移、媒体盘检查及 FFmpeg/ASR 可用信息 |
| GET | `/api/capabilities` | 无 | `ai/asr/payment/free_daily_limit` |
| POST | `/api/parse` | 可选 | 解析结果或 202 任务 |
| POST | `/api/download` | 可选 | 附件或 202 任务 |
| POST | `/api/direct-url` | 可选 | 单一媒体直链或 202 任务 |
| GET | `/api/proxy/thumbnail` | 不透明标识 | 经重编码的 JPEG |
| GET | `/api/jobs/<job_id>` | 任务所有者 | 任务快照 |
| GET | `/api/jobs/<job_id>/events` | 任务所有者 | SSE，可从事件 ID 继续 |
| DELETE | `/api/jobs/<job_id>` | 任务所有者 | 202，发出取消信号 |
| GET | `/api/files/<artifact_id>` | 文件所有者 | 支持 Range 的附件 |
| POST | `/api/summarize` | 必须 | SSE 或 202 任务 |
| POST | `/api/chat` | 必须 | SSE 或 202 任务 |
| GET | `/api/transcripts/<ref>` | 字幕所有者 | 字幕分段分页 |
| GET | `/api/quota` | 必须 | 今日 AI 剩余次数及上限 |
| POST | `/api/auth/register` | 无 | 注册并登录 |
| POST | `/api/auth/login` | 无 | 建立会话 |
| GET | `/api/auth/me` | 必须 | 当前用户及权益 |
| POST | `/api/auth/logout` | 必须 | 撤销当前会话，取消由它发起的未完成任务 |
| POST | `/api/payment/create-checkout` | 必须 | 创建/恢复 Checkout |
| GET | `/api/payment/orders` | 必须 | 本人订单列表 |
| GET | `/api/payment/orders/<order_no>` | 订单所有者 | 本人订单状态 |
| POST | `/api/payment/webhook` | Stripe 签名 | `{"received":true}` 或拒绝/重试 |

## 媒体、任务与下载

- **解析**接受 `{"url":"https://www.youtube.com/…"}`（也接受含 HTTPS 链接的分享文字）。返回视频 `id/title/duration/duration_string/uploader/platform`、`formats` 和 `capabilities`；`thumbnail` 仅为服务端生成的同源路径或 `null`。画质 `formats[]` 包含 `format_id/ext/label/has_audio` 等，某些大小或音轨无法预知。
- **下载/直链**接受 `url` 和可选 `format_id`（优先使用解析结果；不指定则用服务端默认格式）。没有单一音视频直链时返回 `DIRECT_UNAVAILABLE`，不要将视频轨冒充完整下载。真实直链可能由平台设置短时有效或附来源限制。
- 上述三个 `POST` 以及两个 AI `POST` 可传 `"background":true`，响应 `202` 与 `job_id/status/stage/last_event_id/result/error`。可选 `Idempotency-Key`（16–80 位字母、数字、`_` 或 `-`）；同一个意图复用键，不能用同一键改参数。任务到期后重新发起要使用新键。不要用不受保护的自动重试循环。
- 查询快照时 `status` 是 `queued/running/succeeded/failed/cancelled`。成功后 `result` 是对应结果；后台下载结果包含 `download_url/filename/size`。访问 `download_url` 触发原生附件下载；带 Range 获取 `206`。未启用后台模式的 `POST /api/download` 直接返回附件。
- 缩略图只接受 `id` 查询参数，不接受任意上游 URL。任务、文件和字幕均有 TTL，越权或过期返回 `404`；单实例重启会让未取走的短时结果失效。

## AI、配额与字幕

摘要接受 `{"url":"https://www.youtube.com/…","language":"zh","allow_asr":false}`。`language` 可为 `zh/en/ja/ko/original`。问答接受 `{"transcript_id":"…","question":"…","language":"zh"}`，或者提交 `url` 由服务端提取资料；不使用客户端的 `subtitle_text`。输出前没有可用字幕或必须阶段失败时释放预占；摘要结算后导图失败不回滚摘要。问答使用相同免费池，VIP 的 `remaining` 为 `-1`。文件 TTL 内字幕可分页：`?offset=120` 返回 `segments/next_offset/segment_count/language`，结束时 `next_offset:null`。

后台使用 `GET /api/jobs/<job_id>/events?after=N`（也接受 `Last-Event-ID`）。兼容模式下两个 AI `POST` 直接返回 SSE。验证鉴权、输入与配额后才开启流；此后业务错误使用事件终止。`done` 和 `error` 二者必有其一（传输提前断开需按中断处理）。每帧以空行结束，数据是 JSON（`done` 例外）。示例：

```text
id: 12
event: summary
data: "一段摘要文字"

```

| 事件 | 载荷 |
|---|---|
| `progress` | `{stage,part?,total?}`；很久无事件时有注释心跳 |
| `subtitle` | `{transcript_id,has_subtitle,language,subtitle_type,segments,segment_count,full_text,has_more}`；`segments/full_text` 仅前 120 段预览 |
| `summary` / `answer` | JSON 字符串；追加入当前用户界面前按不可信内容处理 |
| `mindmap` | `{"markdown":"# 主题\\n## 要点"}`；前端只取标题纯文本 |
| `quota` | `{"remaining":2,"limit":3}` |
| `notice` | `{code,message}`；非关键阶段失败或输出长度提醒 |
| `error` | `{code,message,detail}`；终止 |
| `done` | `[DONE]`；终止 |

若收到 `EVENTS_EXPIRED`，快照可能仍可读取，先查状态，不要自动重新扣次。长任务、超额、上游拒绝、无字幕、配置不足分别有错误代码。

## 用户与支付

- 注册和登录均接受 `email/password`，`session_mode` 可选。新密码至少 12 个字符且最多 72 个 UTF-8 字节；登录仍接受原有合法的短密码。用户响应包含 `id/email/is_vip/vip_expire_at`。过期或撤销后登录，重复认证失败可能返回 `429`。
- `POST /api/payment/create-checkout` 接受 `{"plan_type":"monthly"}`，必须发 `Idempotency-Key`。结果包含 `order_no/amount/currency/status/plan_type/paid_at/created_at`、按需含 `checkout_url/session_id`。临时错误以相同键重试；`checkout_url:null` 时查订单，不创建第二单。
- `GET /api/payment/orders?limit=20&cursor=…` 只返回当前用户订单；`data` 是列表，`next_cursor` 为下一页标识或 `null`。订单状态：`creating/pending/creation_failed/payment_failed/expired/paid/refunded`，已付仅由服务端确认。回跳参数 `payment/order_no` 不是支付凭证。
- Webhook 使用 Stripe 快照事件及原始请求体签名。事件：`checkout.session.completed`、`checkout.session.async_payment_succeeded`、`checkout.session.async_payment_failed`、`checkout.session.expired`、`charge.refunded`、`charge.dispute.created`。无关事件可确认；状态或金额不匹配进入审核；已知订单尚未绑定可重试。仅有效支付在事务内设置 `paid` 和发放权益，重复通知不会重复发放。
