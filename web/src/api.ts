import type { ProjectDetail, ProjectSummary } from "./types";

const DEMO: ProjectDetail = {
  summary: {
    id: "demo-g01",
    title: "Hello Todo 静态页",
    status: "completed",
    stage: "delivery",
    activity: "交付完成",
    updated_at: "刚刚",
  },
  requirement: "做一个单文件静态待办页，只交付 index.html，双击打开。",
  spec: {
    id: "SPEC-DEMO",
    version: 1,
    decisions: [
      { id: "DEC-01", choice: "只交付 index.html，file:// 打开，无服务端" },
      { id: "DEC-02", choice: "空输入不新增，添加后清空输入框" },
    ],
  },
  plan: {
    id: "PLAN-DEMO",
    version: 2,
    tasks: [
      {
        id: "T1", title: "实现单文件页面", phase: "development", role: "develop",
        state: "done", outputs: ["index.html"], checks: [{ check_id: "unit_tests", status: "passed" }],
        attempts: 1, depends_on: [],
      },
      {
        id: "T2", title: "验证页面行为", phase: "verification", role: "review",
        state: "done", outputs: ["tests/site.test.mjs"], checks: [{ check_id: "unit_tests", status: "passed" }],
        attempts: 1, depends_on: ["T1"],
      },
      {
        id: "T3", title: "整理交付说明", phase: "documentation", role: "docs",
        state: "done", outputs: ["README.md"], checks: [], attempts: 1, depends_on: ["T2"],
      },
    ],
  },
  run: {
    id: "RUN-DEMO", state: "completed", stage: "delivery",
    tasks: [],
    events: [{ seq: 1, type: "task.completed", task_id: "T1", payload: { message: "node --test passed" } }],
  },
  delivery: {
    release_id: "demo-release",
    files: ["index.html", "source.zip", "task.md", "workflow.json"],
    manifest: { source: "demo" },
  },
};

async function get<T>(path: string, fallback: T): Promise<T> {
  try {
    const response = await fetch(`/api/v2${path}`);
    if (!response.ok) throw new Error(String(response.status));
    return (await response.json()) as T;
  } catch {
    return fallback;
  }
}

export async function fetchProjects(): Promise<ProjectSummary[]> {
  return get("/projects", [DEMO.summary]);
}

export async function fetchProject(id: string): Promise<ProjectDetail> {
  return get(`/projects/${id}`, DEMO);
}

export async function createProject(markdown: string, gates: string[] = []): Promise<ProjectSummary> {
  const response = await fetch("/api/v2/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ markdown, gates }),
  });
  if (!response.ok) throw new Error(`create failed: ${response.status}`);
  const detail = (await response.json()) as ProjectDetail;
  return detail.summary;
}
