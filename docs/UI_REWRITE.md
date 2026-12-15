# SE-Agent v2 新 UI 设计

> 决策：**不保留现有 UI**。旧页面、旧 `prototypes/studio.js`、旧前端路由和旧状态管理全部不进入 v2。  
> 只保留旧 UI 的信息架构经验（项目 → 方案 → 计划 → 运行 → 交付），不复用代码。

---

## 1. 技术栈

| 层 | 选型 | 说明 |
|---|---|---|
| 构建 | Vite + TypeScript | 快、类型安全 |
| 框架 | React 19 | 生态成熟 |
| 路由 | React Router | 项目/运行/任务页面 |
| 数据 | TanStack Query | 轮询/缓存/失效 |
| 图 | React Flow | 任务 DAG、节点状态 |
| 本地状态 | Zustand | 选中节点、面板状态 |
| 样式 | Tailwind CSS + shadcn/ui | 统一组件 |
| 事件 | SSE（优先）或 WebSocket | 阶段、任务、日志 |
| 测试 | Playwright + axe-core | E2E、可访问性 |
| 类型 | OpenAPI → TypeScript | 与 FastAPI 同源 |

---

## 2. 页面与核心路径

### P1 项目首页

- 项目列表、状态、最近活动；
- 新建需求；
- 进入主理人对话；
- 继续/暂停/重试。

### P2 主理人对话

- 消息时间线；
- 阶段进度；
- 门禁确认；
- 设置（分组、并发、门禁、模式）；
- 失败原因和恢复动作。

### P3 规格

- 需求条目；
- 决策表 DEC；
- 待决项 OPEN；
- 版本 diff；
- 确认/退回。

### P4 计划

- 任务 DAG（React Flow）；
- 节点：角色、产物、验收命令、尝试次数；
- 任务详情：`task.md`、依赖、写路径、AC、证据；
- 计划评审意见；
- 计划修复。

### P5 运行板

- 任务列/看板或 DAG；
- 每个任务的 attempt、日志、检查结果；
- 失败分类；
- 重试/修复；
- 实时事件。

### P6 交付

- release 文件；
- manifest；
- source.zip 下载；
- 验收证据；
- 恢复说明。

### P7 设置

- 模型/网关；
- 执行器（Claude Code/Aider）；
- 工作区；
- 门禁策略；
- 权限与安全。

---

## 3. 事件协议

新 UI 只消费 v2 API，不读旧页面状态。

```json
{
  "seq": 42,
  "run_id": "RUN-01",
  "type": "task.progress",
  "task_id": "T2",
  "attempt_id": "T2.1",
  "at": "2026-12-10T10:00:00+08:00",
  "payload": {"message": "running node --test"}
}
```

要求：

- `seq` 单调递增；
- 断线重连从 `Last-Event-ID` 恢复；
- UI 不根据消息文本猜状态；
- 事件类型有限枚举；
- 所有 payload 有 JSON Schema。

---

## 4. 设计原则

1. **状态来自服务端**：不在前端推断阶段/任务状态。
2. **一屏一件事**：首页、对话、规格、计划、运行、交付分开。
3. **证据可见**：任务详情直接展示命令、退出码、日志、AC 映射。
4. **失败可操作**：每个失败给出分类、原因、下一步。
5. **不复制旧 UI**：不保留旧 HTML/CSS/JS，不兼容旧路由。
6. **可访问性**：键盘、对比度、ARIA；axe 检查纳入 CI。

---

## 5. UI 评测

### 5.1 Playwright 流程

```text
U01 新建项目 → 对话出现 → 阶段推进
U02 规格页 → 决策/待决项可见 → 确认
U03 计划页 → 节点/依赖/AC 可见
U04 任务详情 → 日志/检查/证据可见
U05 失败任务 → 分类和重试按钮
U06 交付页 → release/source.zip 可下载
U07 断线重连 → 事件恢复
```

### 5.2 指标

- 核心路径成功率；
- 控制台错误数 = 0；
- axe 严重问题 = 0；
- 关键页面截图基线差异；
- 首屏时间；
- 事件延迟。

### 5.3 通过标准

- 7/7 流程通过；
- 无阻塞性可访问性问题；
- 无前端异常；
- 与 API 契约一致；
- 旧 UI 不再被引用。

---

## 6. 当前实现

已建 `web/`：

- React 19 + TypeScript + Vite；
- React Router / TanStack Query / React Flow；
- 项目列表、项目概览、计划 DAG + 任务表、运行、交付；
- `pnpm build` 通过；
- API 不可用时回退 demo 数据。

已有 `v2/api` FastAPI 契约：

- `/api/v2/health`
- `/api/v2/projects`
- `/api/v2/projects/{id}`
- `/api/v2/runs/{id}/events`

已新增 `WorkbenchRepository`：

```text
SE_AGENT_API_SOURCE=workbench
SE_AGENT_WORKBENCH_URL=http://127.0.0.1:8008
```

它把现有工作台的 job/project/plan/run/delivery 映射成 v2 API；已验证 25 个真实项目。

Playwright（系统 Edge，不下载额外浏览器）已跑：

- 项目列表真实数据；
- 计划 DAG + 任务契约；
- 运行检查/事件；
- 交付文件；
- 新建需求表单提交与跳转（POST 走 API）。

5/5 passed。  
当前还没有 axe；新建需求已经能提交，门禁/重试写操作仍未接。

## 7. 实施顺序

1. 设计 token / 布局 / 组件库；
2. 项目首页 + 主理人对话；
3. 规格 + 计划（React Flow）；
4. 运行板 + 任务详情；
5. 交付 + 设置；
6. Playwright + axe；
7. 旧 UI 下线。

---

## 7. 与后端的关系

- 后端 FastAPI 提供 `/api/v2/*`；
- OpenAPI 生成 TS 类型；
- SSE 提供事件；
- 旧 API 仅为迁移期兼容，不服务新 UI；
- 旧 UI 不保留，不做双前端长期维护。
