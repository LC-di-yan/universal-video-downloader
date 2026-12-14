# 文档索引与开发验证

- [产品与快速开始](../README.md) · [接口契约](API.md) · [AI 技术说明](AI功能核心技术说明.md) · [部署与运维](部署与运维.md)
- 后端边界：`main.py` 负责应用工厂和中间件；`api_*.py` 负责协议；`auth / quota / payments / database` 管会话、计费和资金一致性；`egress / media / downloader / douyin / artifacts` 管媒体和文件；`transcripts / asr / llm / prompts / summarizer` 管 AI；`jobs` 管单双池、取消与事件。
- 前端边界：`src/api` 负责 HTTP/SSE；`src/composables` 负责用户、支付、媒体和总结状态；`components/analysis` 按摘要、字幕、导图、问答分视图。

## 本地与 CI

后端在 `backend/` 目录运行（选择虚拟环境 Python；Windows 用 `.venv\Scripts\python`）：

```sh
python -m pip install --require-hashes -r requirements-dev.txt
python -m ruff check .
python -m pytest
```

前端在 `frontend/` 目录运行：

```sh
npm ci
npm run lint
npm test
npm run build
npm run test:bundle
npx playwright install chromium
npm run test:e2e
```

浏览器测试用本地 Flask、SQLite 和已安装的后端测试依赖，外部平台、LLM 与 Stripe 由夹具替代。默认用当前 `python`；可设置 `TEST_PYTHON` 指向后端虚拟环境。不能下载浏览器时可为本地检查设置 `TEST_CHROMIUM_PATH` 使用已有 Chrome/Chromium。容器的 CI 另外验证 Nginx、隔离网络、FFmpeg、持久库备份及重启。CI 不需要真实支付或 AI 凭据。

通过 `uv pip compile` 重新锁定 Python（从仓库根目录执行）：

```sh
uv pip compile backend/requirements.in --universal --python-version 3.12 --generate-hashes --no-header -o backend/requirements.txt
uv pip compile backend/requirements-dev.in --universal --python-version 3.12 --generate-hashes --no-header -o backend/requirements-dev.txt
uvx pip-audit --require-hashes -r backend/requirements.txt
cd frontend
npm audit --audit-level=high
```

前端锁定官方 npm 源；企业镜像替换前确认锁的完整性哈希，并验证 Windows/Linux 构建。yt-dlp 与媒体工具升级必须经过字幕、下载和合并回归，不在生产容器启动时自动下载或升级。首屏预算包括入口的所有静态 JS/CSS gzip（≤140 KiB），且不加载总结及导图库；测试记录的是构建产物，不替代真实网络的移动端 LCP。
