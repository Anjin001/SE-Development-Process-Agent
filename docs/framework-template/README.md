# SE-Agent 任务执行 Agent（LangGraph 模板）

这是一个**任务执行层**模板，不是完整工作台。完整产品的规格、计划、任务契约、Git、验收和交付仍在现有代码里；本模板只替换“Agent 如何循环调用工具”。

## 目录

```
state.py          # 工作流状态
tools.py          # 文件 / 命令 / 列表工具
agent.py          # LangGraph ReAct Agent
workflow.py       # 领域工作流骨架（规格→计划→执行→复核→交付）
adapter.py        # 接入现有 Worker 的 TaskExecutor
requirements.txt
.env.example
```

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

`requirements.txt` 使用最低版本约束；上线前请按团队锁定的版本重新生成 lock 文件。

## 运行任务 Agent

```python
from agent import build_task_agent

agent = build_task_agent()
result = agent.invoke({
    "messages": [{
        "role": "user",
        "content": "实现 index.html：标题 Hello Todo，一个输入框和添加按钮；运行 node 检查后结束。",
    }]
})
print(result["messages"][-1].content)
```

## 接入现有 Worker

```python
from adapter import LangGraphTaskExecutor

executor = LangGraphTaskExecutor()
artifacts = executor.execute(task, context)
```

`adapter.py` 只负责把现有任务契约转成 LangGraph 消息，并把工具调用结果转回任务产物；`worker._real_artifacts` 的校验、容器测试、Git 提交仍然保留。

## 重要边界

- 不要让框架直接写数据库或提交 Git；这些仍由现有领域层负责。
- 不要把规格/计划逻辑塞进 Agent prompt；它们必须是可版本化的领域对象。
- 模板里的 `workflow.py` 是骨架，节点应调用现有 `steward_pipeline` / `workspace` 服务，而不是重新实现。
- 先在 1–2 个真实项目上 A/B，再替换现有 `AgentHarness`。
