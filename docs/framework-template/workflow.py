"""Skeleton of the domain workflow. Nodes call existing services, not prompts alone."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from state import WorkbenchState


class WorkflowNodes:
    """Inject the existing SE-Agent services here.

    spec/plan/dispatch/review/deliver are domain operations that already live in
    se_agent/steward_pipeline.py, se_agent/workspace.py and se_agent/delivery.
    Keep them deterministic and versioned; only execute uses the agent.
    """

    def __init__(self, spec, plan, execute, review, deliver):
        self.spec = spec
        self.plan = plan
        self.execute = execute
        self.review = review
        self.deliver = deliver


def build_workflow(nodes: WorkflowNodes, checkpoint_db: str):
    builder = StateGraph(WorkbenchState)

    builder.add_node("spec", nodes.spec)
    builder.add_node("plan", nodes.plan)
    builder.add_node("execute", nodes.execute)
    builder.add_node("review", nodes.review)
    builder.add_node("deliver", nodes.deliver)

    builder.add_edge(START, "spec")
    builder.add_edge("spec", "plan")
    builder.add_edge("plan", "execute")
    builder.add_edge("execute", "review")
    builder.add_conditional_edges(
        "review",
        lambda state: "execute" if state.get("review", {}).get("status") == "rejected" else "deliver",
        {"execute": "execute", "deliver": "deliver"},
    )
    builder.add_edge("deliver", END)

    Path(checkpoint_db).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(checkpoint_db, check_same_thread=False)
    checkpointer = SqliteSaver(conn)
    # interrupt_before=["review"] 可按产品门禁开启
    return builder.compile(checkpointer=checkpointer)
