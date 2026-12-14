# 前端开发

使用 Vue 3、Vite、Tailwind CSS 和 Axios。普通请求共用本地 API 客户端；SSE 用 Fetch、ReadableStream 与同一错误协议处理。摘要组件与导图库按需加载，图标由本地 SVG Sprite 提供。

```sh
npm ci
npm run dev
npm run lint
npm test
npm run build
npm run test:bundle
```

开发默认同源代理 `/api/*` 到 `http://127.0.0.1:8000`，可通过 `VIDEO_API_TARGET` 修改。生产运行使用 [部署说明](../docs/部署与运维.md)中的 Nginx，而不是 Vite server。浏览器测试见[开发验证](../docs/README.md)。
