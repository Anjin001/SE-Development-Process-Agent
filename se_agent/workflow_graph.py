"""LangGraph routing over the workbench's committed SQLite checkpoints."""
from typing import TypedDict


class GraphState(TypedDict):
    job: str
    stage: str


def build_workflow_graph(stages, read_stage, execute_stage):
    try:
        from langgraph.graph import END, START, StateGraph
    except ModuleNotFoundError as exc:
        if exc.name != "langgraph":
            raise
        return None

    node_names = {stage: "step_" + stage for stage in stages}
    graph = StateGraph(GraphState)

    def stage_node(stage):
        def execute(state):
            job = state["job"]
            if read_stage(job) == stage:
                execute_stage(job)
            following = read_stage(job)
            # Yield a stage that still waits on execution, confirmation or I/O.
            # The outer workbench loop will read SQLite again before re-entering.
            return {"stage": following if following != stage else ""}

        return execute

    def route(state):
        return node_names.get(state["stage"], END)

    routes = [*node_names.values(), END]
    graph.add_conditional_edges(START, route, routes)
    for stage, name in node_names.items():
        graph.add_node(name, stage_node(stage))
        graph.add_conditional_edges(name, route, routes)
    return graph.compile()
