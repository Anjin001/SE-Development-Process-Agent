# SE-Agent v2 Web

全新 UI，不复用 `prototypes/studio.js`。

## 技术栈

- React 19 + TypeScript
- Vite
- React Router
- TanStack Query
- React Flow（计划 DAG）

## 命令

```powershell
pnpm install
pnpm build
pnpm dev
pnpm test:e2e   # 需要 API 8011 和 dev server 5174
```

开发服务器默认 `http://127.0.0.1:5173`，`/api` 代理到 `http://127.0.0.1:8010`。

## 当前页面

- 项目列表
- 项目概览：规格决策
- 计划：React Flow DAG + 任务表
- 运行：任务/检查/事件
- 交付：release 文件和 manifest

## 当前限制

- API 客户端在 `/api/v2` 不可用时回退到 demo 数据，便于独立开发 UI；
- 后端尚未把 `/api/v2` 接到现有 WorkbenchStore；
- 旧 UI 不保留，旧路由不兼容。
