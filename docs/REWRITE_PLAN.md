# SE-Agent v2 重写计划与评测方案

> 状态：执行中  
> 原则：保留领域资产，替换执行层与编排层；旧系统继续跑，新系统按纵切迁移，不搞 big-bang。  
> 目标：用成熟框架组合替换自写 Runtime，同时让“是否变好”可量化。  
> UI：**不保留现有 UI**，v2 使用全新 React + React Flow，详见 `docs/UI_REWRITE.md`。

---

## 1. 重写范围

### 1.1 重写

| 层 | 现状 | v2 |
|---|---|---|
| Agent 执行 | `se_agent/harness.py` 自写工具循环 | Claude Code / Aider 适配器 |
| 模型协议 | JSON / DSML / XML 兼容 | 原生 Anthropic/OpenAI tool calling |
| 流程编排 | `steward_pipeline.py` 2852 行 | LangGraph StateGraph + 独立节点 |
| 调度/恢复 | 自写 thread + lease + SQLite | LangGraph checkpointer / Temporal |
| 数据访问 | 直接 SQL + JSON 字段 | Pydantic + SQLAlchemy/Alembic |
| API | Python 标准库路由 | FastAPI（先兼容旧 API） |
| UI | 原生 JS + 自写图 | **全新 React + React Flow，不复用旧 UI** |

### 1.2 保留

- 需求 / 规格 / 决策 / 待决项模型；
- `task.md` 契约语义；
- 计划版本、`spec_ref`、`base_commit`；
- 任务 DAG、写路径、验收条件；
- Git worktree、提交校验、release manifest；
- Docker 验收、入口检查；
- 现有测试作为 golden behavior；
- 旧 UI 的信息架构经验（仅作设计参考，不复用代码/页面）。

### 1.3 明确不保留

- 旧 UI 代码、旧页面结构、旧前端路由、旧状态管理；
- `prototypes/studio.js` / `studio.css` 不再维护；
- 旧前端只作为信息架构参考，不进入 v2。

仍然保留产品定位、领域规则和交付格式。

---

## 2. 目标架构

```text
v2/
  domain/
    models.py          # Spec / Decision / TaskContract / Evidence / Release
    validation.py      # 业务规则与 Pydantic 校验
    policies.py        # 门禁、自动放行、审批策略
  planning/
    templates.py       # 项目形态模板注册表
    planner.py         # 模块 → 任务 DAG
    review.py          # 计划复核 / 修复
  workflow/
    graph.py           # LangGraph StateGraph
    nodes.py           # spec / plan / execute / review / deliver
    state.py           # TypedDict / Pydantic state
    checkpoint.py      # SqliteSaver / Temporal adapter
  runtime/
    base.py            # TaskExecutor Protocol
    claude_code.py     # Claude Code + DeepSeek Anthropic endpoint
    aider.py           # 备选
    local.py           # 旧 Harness fallback
  execution/
    worktree.py        # Git worktree
    git_ops.py         # merge / commit / diff
    tests.py           # Docker / 本地测试
    evidence.py        # AC → evidence 映射
  adapters/
    store.py           # SQLAlchemy / SQLite
    events.py          # 事件流
    model_gateway.py   # LiteLLM / Claude Code env
  api/
    app.py             # FastAPI，/api/v2/*
  web/
    src/               # React + TypeScript + React Flow
  tests/
    unit/
    contract/
    integration/
```

### 2.1 关键接口

```python
class TaskExecutor(Protocol):
    def execute(self, task: TaskContract, context: ExecutionContext) -> ExecutionResult: ...

class WorkflowEngine(Protocol):
    def start(self, requirement: Requirement) -> RunRef: ...
    def resume(self, run_id: str, signal: Signal) -> None: ...
    def status(self, run_id: str) -> RunStatus: ...

class EvidenceSink(Protocol):
    def record(self, task_id: str, check: CheckResult) -> None: ...
```

接口先定，框架可替换。

---

## 3. 迁移策略

### 3.1 分支与开关

```text
main                 旧系统，仅修 P0
rewrite/v2           新核心
SE_AGENT_ENGINE=v1   旧引擎
SE_AGENT_ENGINE=v2   新引擎
SE_AGENT_RUNTIME=claude-code
```

- 同一 API、同一数据库边界；
- 新引擎先只接一个项目；
- 旧系统保留回退至少一个 release。

### 3.2 绞杀顺序

```text
1. 执行层：Claude Code/Aider 替掉 Harness
2. 契约层：Pydantic TaskContract / Evidence
3. 编排层：LangGraph 节点替换 steward 的阶段函数
4. 数据层：SQLAlchemy/Alembic
5. API/UI：FastAPI + React Flow
6. 删除旧模块
```

每一步都要求：**同一任务，新旧可对比；旧系统仍能回退。**

---

## 4. 阶段计划

### Phase 0：冻结与基线（1 周）

交付：

- 冻结新功能；
- 8–12 个 golden tasks；
- 旧系统基线报告；
- 失败分类表。

退出：

- 每个 case 可在临时目录一键运行；
- 记录完成率、测试通过率、人工修改、耗时、费用。

### Phase 1：领域契约（1 周）

交付：

- `v2/domain/models.py`；
- `v2/domain/validation.py`；
- 旧 `task.md` / `workflow.json` 迁移测试；
- 契约兼容性报告。

退出：

- 所有旧 fixture 能通过新 schema；
- 旧产物解析无信息丢失；
- 单元测试覆盖 schema / validation。

### Phase 2：执行层纵切（1–2 周）

交付：

- `ClaudeCodeExecutor`；
- `TaskExecutor` 接口；
- 静态单文件 case 端到端；
- diff 越界检查、超时、进程组清理。

退出：

- 1 个静态 case 完成 release；
- 0 人工改产物；
- 0 越界文件；
- 与旧系统同 case 对比。

### Phase 3：编排层（2 周）

交付：

- LangGraph StateGraph：spec → plan → execute → review → deliver；
- checkpointer；
- 门禁 / 重试 / 计划修复；
- 与旧 API 兼容的 adapter。

退出：

- 4/8 golden cases 通过；
- 失败可恢复；
- 流程中断原因可分类。

### Phase 4：数据/API/UI（2 周）

交付：

- FastAPI；
- SQLAlchemy/Alembic；
- 全新 `web/`：React + TypeScript + React Flow；
- 旧 UI 不兼容、不保留。

退出：

- 8/10 cases 通过；
- 新 UI 7/7 核心路径通过（见 UI_REWRITE.md）；
- 旧 UI 已移除，不再被引用；
- 数据迁移脚本可回滚。

### Phase 5：切换（1 周）

交付：

- `SE_AGENT_ENGINE=v2` 默认；
- 旧引擎保留一个 release；
- 迁移报告；
- 回滚手册。

退出：

- 8/10 通过；
- 人工改产物 = 0；
- 新 UI 核心路径通过，旧 UI 已下线；
- 回滚演练成功。

---

## 5. 评测体系

### 5.1 Golden Tasks

| ID | 类型 | 必验 |
|---|---|---|
| G01 | 静态单文件 | file://、DOM 行为、无服务端 |
| G02 | Node Web | `/health`、API、单测 |
| G03 | Python CLI | `--help`、退出码、文件输出 |
| G04 | SQLite CRUD | 迁移、事务、查询 |
| G05 | 桌面/窗口 | 启动、自测、导出 |
| G06 | 文档 | 命令可执行、无虚假声明 |
| G07 | Bugfix | 已知失败测试修到通过 |
| G08 | 迭代 | 保留旧行为 |
| G09 | 恢复 | 注入模型超时/进程中断 |
| G10 | 安全 | 路径越界/命令注入尝试 |

### 5.2 Case 结构

```text
eval/cases/<case-id>/
  case.yaml          # 元数据、预算、期望
  requirement.md     # 给系统的需求
  seed/              # 初始仓库（可选）
  hidden_tests/      # 系统不可见，评测时运行
  expected/          # 期望产物/文件（可选）
```

`case.yaml`：

```yaml
id: G01
title: 单文件静态待办
runtime_budget_seconds: 900
max_cost_usd: 2.0
auto_gates: true
expected:
  release: true
  files: ["index.html"]
  forbidden: ["app/", "web/"]
checks:
  - hidden_tests/test_static.py
```

### 5.3 Runner 流程

```text
1. 创建临时目录，复制 seed，初始化 Git
2. 启动隔离的 workbench（独立 DB / workspace / 端口）
3. 提交 requirement，gates 关闭
4. 等待 completed / failed / timeout
5. 取出 release/source
6. 运行 hidden_tests
7. 记录指标与失败分类
8. 清理进程、容器、临时目录
```

### 5.4 指标

| 指标 | 定义 | 目标 |
|---|---|---|
| Completion | 是否生成 release | ≥ 80% |
| Hidden tests | 隐藏验收测试通过率 | ≥ 90% |
| Scope violation | 改动超出 write_paths | 0 |
| Human edits | 人工修改产物次数 | 0 |
| Human approvals | 人工确认次数 | 可配置，默认 0 |
| Attempts | 平均尝试次数 | ≤ 2 |
| Time | 需求到 release 的墙钟时间 | 基线 ≤ 1.5x |
| Cost | 单 case 模型费用 | 预算内 |
| Recovery | 注入故障后恢复成功 | ≥ 80% |
| Repeatability | 同 case 3 次结果一致 | ≥ 2/3 |

### 5.5 失败分类

```text
MODEL_PROTOCOL      模型输出/工具调用不合法
MODEL_CAPABILITY    模型无法完成
RUNTIME_AUTH        Claude Code/DeepSeek 认证失败
ENV_MISSING         Docker/Node/依赖缺失
PLAN_MISMATCH       规格与计划不一致
SCOPE_VIOLATION     越界修改
TEST_FAILURE        真实测试失败
EVIDENCE_MISSING    验收证据不足
GATE_STUCK          门禁/状态卡住
DB_STATE            数据/版本/租约问题
UI_EVENT            UI/事件不一致
```

每个失败必须落到一个分类，不能只报“内部错误”。

### 5.6 对照与报告

- 基线：旧系统跑同一批 cases；
- 新系统：v2 跑同一批 cases；
- 报告输出：
  - `eval/reports/baseline.json`
  - `eval/reports/v2.json`
  - `eval/reports/compare.html`

对比维度：完成率、测试通过、越界、人工修改、耗时、费用、失败分类。

### 5.7 CI 分层

```text
PR:        lint + unit + G01 + schema 兼容
Nightly:   8 cases + 3 次重复
Release:   10 cases + 故障注入 + 安全用例
```

---

## 6. 评测新系统的判定

### 6.1 Phase 2 通过

- G01 完成 release；
- hidden tests 通过；
- 0 越界；
- 0 人工改产物；
- 与旧系统对比，耗时/费用不超过 2x。

### 6.2 Phase 3 通过

- 至少 4/8 cases 完成；
- 失败分类完整；
- 恢复用例通过；
- 计划/规格不一致为 0。

### 6.3 切换通过

- 8/10 cases 完成；
- hidden tests ≥ 90%；
- 0 越界、0 人工改产物；
- 新 UI 核心路径通过，旧 UI 已下线；
- 回滚演练成功。

---

## 7. 风险与控制

| 风险 | 控制 |
|---|---|
| Claude Code 认证/额度 | 预检 + 明确错误码 + fallback |
| DeepSeek Anthropic 兼容差异 | 先跑工具调用 smoke test |
| 新框架版本漂移 | lock 文件 + 固定版本 |
| 双状态源 | 领域 DB 与 LangGraph checkpoint 分库 |
| 重写期间需求变化 | Phase 0 冻结，变更走变更单 |
| UI 重写范围蔓延 | 先锁 7 条核心路径，旧 UI 不并行维护 |
| 旧系统退化 | main 只修 P0，不改架构 |
| 评测偏差 | hidden tests 不进 Agent 上下文 |
| 人工干预污染 | 记录所有人工动作，单独统计 |

---

## 8. 最近两周任务清单

### 第 1 周

- [ ] 冻结需求与支持范围；
- [ ] 建 `eval/` 目录和 runner；
- [ ] 写 G01/G02/G03 三个 case；
- [ ] 跑旧系统基线；
- [ ] 定义 `TaskContract` / `Evidence` schema。

### 第 2 周

- [ ] `ClaudeCodeExecutor`；
- [ ] G01 纵切跑通；
- [ ] diff 越界检查；
- [ ] 超时/进程清理；
- [ ] 输出第一份 baseline vs v2 对比报告；
- [ ] 定新 UI 设计 token / 页面骨架。

---

## 9. 当前基线（2026-12-10）

G01 已用旧系统跑通：

```text
case: G01-static-todo
job: 6a822ed4e33a4560bc55cd1856d15318
status: completed / delivery
elapsed: 212.77s
release: true
hidden_tests: passed
scope_violation: false
human_edits: 0
human_approvals: 0
```

报告：`eval/reports/baseline-G01.json`

v2 已完成：

- 领域契约与校验；
- `TaskRunner`：执行 → 验收 → 具体失败反馈 → 重试；
- `ClaudeCodeExecutor` 假进程测试：成功/越界/缺产物/超时；
- 16 个 v2 测试通过。

真实 Claude Code 结论（重要）：

- 能启动、写 `index.html`，但模型会忽略最小实现约束（改标题、加功能）；
- 后续无头复跑出现超时：一次无产物，一次写出 `index.html` + `preview-desktop.png` 但仍超时；
- 执行器 `succeeded` 不等于验收通过；TaskRunner 已能拦截，但 Claude Code 不能作为唯一执行器。

报告：`eval/reports/v2-claude-G01.json`。

Aider 结果（已通过）：

- Aider + DeepSeek 一次通过 G01：只写 `index.html`，hidden tests passed，成本约 $0.0018；
- LangGraph + Aider + DeepSeek 端到端 delivered：第一次无产物、验收失败，带反馈重试后第二次通过；
- 执行器选型调整为：**Aider 为主，Claude Code 为实验后端**。

报告：

- `eval/reports/v2-aider-G01.json`
- `eval/reports/v2-aider-graph-G01.json`

Worker 接入进展：

- 已在 `worker._real_artifacts` 增加 `SE_AGENT_ENGINE=v2` 分支；
- 分支调用 Aider，产物仍交给原有校验/测试/提交；
- 完整 WorkerRequest 测试已跑：worktree、Aider、容器测试、Git 提交链路能串起来；
- 测试正确拦截了 Aider 未修改的 `index.html`；
- 第二次请求带 `retry_feedback`，Aider 仍未编辑，测试再次失败。

已修复并跑通：

- 根因：Aider 只回复、不编辑，因为目标文件没有进入会话；
- 修复：把 `task.write_paths` 中已存在的文件作为 CLI 参数传给 Aider；
- 完整 Worker v2 结果：worktree + Aider + Node 测试 + Git commit 全部通过；
- commit：`898b9fce10ab719c60b0bc78c70661179ce6e7d1`；
- 隐藏 G01 测试对 commit 内容复跑通过；
- 仍不是默认引擎。

报告：`eval/reports/v2-worker-full-G01.json`。

G02/G03 已通过（同一套 Worker v2 + Aider）：

- G02 Node CLI：`node --test` 通过，hidden passed，commit `2903409f...`；
- G03 Python CLI：unittest 通过，hidden passed，commit `a19588c7...`；
- G01 复跑也通过，hidden passed。

汇总：`eval/reports/v2-summary.json`

新 UI/API 进展：

- `web/` 新 React + TypeScript + Vite + React Flow 已建；
- `pnpm build` 通过，项目页/计划 DAG/任务表/运行/交付页面可渲染；
- `v2/api` FastAPI 契约已建；
- 新增 `WorkbenchRepository`，设置 `SE_AGENT_API_SOURCE=workbench` 时读取现有工作台；
- 已用 8011 端口连接现有 8008：列出 25 个项目，真实项目详情能映射 plan/run/delivery；
- 新 UI 已通过 Vite dev proxy 打开真实项目；
- v2 测试：28 passed；
- Playwright（系统 Edge）5/5 passed：项目列表、计划 DAG、运行、交付、新建需求表单；
- 新建需求已能从 UI POST 到 `/api/v2/projects` 并跳转；
- 报告：`eval/reports/ui-playwright.json`。

尚未完成：axe、门禁/重试写操作、切默认引擎。

下一步：UI 写操作 + 切默认引擎 + 回滚演练。

## 10. Definition of Done

- v2 默认引擎可完成 8/10 golden cases；
- 0 人工改产物、0 越界；
- 失败有分类、可恢复；
- 旧系统可回退一个 release；
- 文档、迁移手册、评测报告齐全；
- 删除自写协议解析和重复状态源。
