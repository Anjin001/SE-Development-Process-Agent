import { useMemo } from "react";
import { Background, Controls, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { TaskView } from "../types";

export function PlanGraph({ tasks }: { tasks: TaskView[] }) {
  const { nodes, edges } = useMemo(() => {
    const columns = new Map<string, number>();
    const depth = (task: TaskView, seen = new Set<string>()): number => {
      if (seen.has(task.id)) return 0;
      seen.add(task.id);
      if (!task.depends_on.length) return 0;
      const parents = task.depends_on
        .map((id) => tasks.find((item) => item.id === id))
        .filter(Boolean) as TaskView[];
      return 1 + Math.max(0, ...parents.map((item) => depth(item, seen)));
    };
    const nodes: Node[] = tasks.map((task) => {
      const level = depth(task);
      const row = columns.get(String(level)) ?? 0;
      columns.set(String(level), row + 1);
      return {
        id: task.id,
        position: { x: level * 250, y: row * 150 },
        data: {
          label: (
            <div className="task-node">
              <div className="task-node-head">
                <strong>{task.id}</strong>
                <span className={`pill ${task.state}`}>{task.state}</span>
              </div>
              <div className="task-node-title">{task.title}</div>
              <div className="task-node-meta">{task.role} · {task.outputs.join(", ") || "无产物"}</div>
              <div className="task-node-meta">尝试 {task.attempts} 次</div>
            </div>
          ),
        },
        type: "default",
      };
    });
    const edges: Edge[] = tasks.flatMap((task) =>
      task.depends_on.map((parent) => ({
        id: `${parent}-${task.id}`,
        source: parent,
        target: task.id,
        animated: task.state === "running",
        style: { stroke: "#94a3b8" },
      })),
    );
    return { nodes, edges };
  }, [tasks]);

  return (
    <div className="graph">
      <ReactFlow nodes={nodes} edges={edges} fitView proOptions={{ hideAttribution: true }}>
        <Background gap={24} color="#dbe4f0" />
        <Controls />
      </ReactFlow>
    </div>
  );
}
