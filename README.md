# VidDownAI · 视频下载与 AI 分析

使用 Vue 3、Vite、Flask 和 SQLite。支持解析已获授权的公开媒体、按画质下载，以及对字幕生成摘要、思维导图和问答。服务不会绕过登录、DRM 或平台访问限制；平台及画质的可用性取决于上游。

| 功能 | 当前行为 |
|---|---|
| 解析与下载 | 无需登录。默认允许 YouTube、B 站、抖音和 Vimeo 的公开链接，可缩减域名；不同平台的字幕、音轨、直链能力不同。 |
| AI 分析 | 登录后手动发起，解析不扣额度。免费用户默认按 UTC 每天共 3 次摘要或问答。有效结果才结算；摘要成功而导图失败仍计一次。 |
| 字幕与转写 | 展示带时间点的字幕。未提供 SRT/VTT/TXT 导出或离线转写。经部署方启用及用户同意后，才会将无字幕视频的部分音频送往 OpenAI Whisper。 |
| 会员 | Stripe 一次性购买一个日历月（¥9.90），非订阅、不会自动扣款；会员不设每日次数上限，但仍有并发及供应商用量上限。 |

## 本机快速开始

要求 Python **3.12**、Node.js **24**（支持 22.12+ 的 22 系列）、npm；安装 FFmpeg 和 ffprobe 后可合并分离音视频并使用可选 ASR。部分 yt-dlp 解析器也需要可执行的 Node.js。

以 PowerShell 为例，后端终端：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install --require-hashes -r requirements.txt
Copy-Item .env.example .env
# 生成一个只在本机使用的值，并手动填入 .env 的 JWT_SECRET；不要粘贴到聊天或提交。
.\.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(48))"
.\.venv\Scripts\python main.py
```

前端终端：

```powershell
cd frontend
npm ci
npm run dev
```

访问 [本机前端](http://localhost:5173)。Vite 将 `/api` 同源代理至 `127.0.0.1:8000`；生产请使用同源代理而不是 Vite 开发服务器。macOS/Linux 虚拟环境 Python 为 `.venv/bin/python`，使用 `cp` 复制配置。

**从旧版升级：先备份 SQLite 和配置，再切换。** 空/示例 JWT 不再允许；旧令牌不可用，用户需要重新登录。现有账户和已有 VIP 到期时间不会重发或清零。公网、真实支付、数据迁移、恢复和代理限制详见[部署与运维](docs/部署与运维.md)。不要以删除数据库作为常规排错方式。

## 配置、接口与验证

- [配置示例](backend/.env.example)：AI 和支付未配置时不可用；解析下载仍可独立使用。
- [API 契约](docs/API.md)：含登录、任务与事件、文件 Range、额度、支付回调。
- [AI 技术说明](docs/AI功能核心技术说明.md)：字幕选择、分片与预算、隐私边界。
- [部署与运维](docs/部署与运维.md)：容器、出站隔离、Stripe、数据库和告警。
- [开发与验证](docs/README.md)：离线测试、可重复构建、依赖审计及发布门禁。

请仅使用有权下载和处理的媒体；部署方应根据当地法规、公网容量和平台授权调整开放范围。
