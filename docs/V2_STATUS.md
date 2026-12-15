# SE-Agent v2 重写状态（Round 12）

> 结论：**重写主体已落地，但尚未切换默认引擎，目标未完成。**  
> 默认仍为 v1；`SE_AGENT_ENGINE=v2` 是显式开关。

---

## 1. 已完成并验证

### 执行层

- Aider + DeepSeek：主执行器；
- Claude Code + DeepSeek：实验后端，因超时/契约遵循问题未作为默认；
- TaskRunner：执行 → 验收 → 具体失败反馈 → 重试；
- LangGraph：StateGraph + InMemory/SQLite checkpoint；
- Worker v2 桥：`SE_AGENT_ENGINE=v2`。

### 任务级 golden cases（完整 Worker）

| Case | 结果 | 证据 |
|---|---|---|
| G01 单文件静态页 | succeeded | hidden passed，commit `73616b37...` |
| G02 Node CLI | succeeded | node:test + hidden passed，commit `2903409f...` |
| G03 Python CLI | succeeded | unittest + hidden passed，commit `a19588c7...` |

报告：`eval/reports/v2-summary.json`

### 新 UI / API

- `web/`：React 19 + TypeScript + Vite + React Flow；
- `v2/api`：FastAPI `/api/v2/*`；
- `WorkbenchRepository`：读取真实工作台 25 个项目；
- Playwright 5/5：项目、计划、运行、交付、新建需求；
- `pnpm build` 通过。

### 测试

- `test_worker_execution`：51 passed；
- v2：28 passed；
- Playwright：5/5。

---

## 2. 未完成

### 完整产品流程

用 `SE_AGENT_ENGINE=v2` 启动工作台跑 G01，流程停在 `confirm` 门禁，未进入 develop。

原因（job `25e8b240...`）：

- 模型生成的规格 DEC-05 要求 `docs/acceptance.md` 真实浏览器验收；
- 计划 T2 只有 `tests/site.test.mjs`，不满足 DEC-05；
- 计划修复/规格退回循环超过阈值，转人工确认；
- 这是规格—计划一致性/模板问题，不是 Aider 执行失败。

### UI 写操作

- 新建需求已能提交；
- 门禁确认、重试、暂停尚未接；
- 没有 axe。

### 默认切换

- 默认仍是 v1；
- 未做回滚演练。

---

## 3. 切换前必须做

1. 修复规格—计划一致性：
   - 当规格要求验收文档时，`team_tasks` 必须给 T2 增加对应 write_paths/outputs；
   - 或把 DEC-05 的验收方式收敛为可执行命令；
2. 用同一 G01 从需求跑到 release，`SE_AGENT_ENGINE=v2`；
3. UI 接门禁/重试；
4. 跑 Playwright 全链路；
5. 设置 `SE_AGENT_ENGINE=v2` 默认；
6. 回滚：`SE_AGENT_ENGINE=v1` + 旧进程/DB，保留一个 release。

---

## 4. 当前结论

- 执行层重写：**已验证**；
- 任务契约/验收/Git：**已保留并验证**；
- 编排层：**LangGraph 可用，但未接管完整工作台**；
- 新 UI/API：**可用，读 + 创建需求**；
- 默认切换：**未完成**。

因此目标保持 active，不能标记 complete。
