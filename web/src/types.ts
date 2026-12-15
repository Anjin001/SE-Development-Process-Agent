export type Stage =
  | "groups" | "race" | "evaluate" | "merge" | "decisions"
  | "confirm" | "plan" | "develop" | "delivery";

export type TaskState =
  | "waiting" | "ready" | "running" | "review" | "done" | "failed" | "input_required";

export interface ProjectSummary {
  id: string;
  title: string;
  status: string;
  stage: Stage;
  activity: string;
  updated_at: string;
}

export interface TaskView {
  id: string;
  title: string;
  phase: string;
  role: string;
  state: TaskState;
  outputs: string[];
  checks: Array<Record<string, unknown>>;
  attempts: number;
  depends_on: string[];
}

export interface ProjectDetail {
  summary: ProjectSummary;
  requirement: string;
  spec: Record<string, unknown>;
  plan: { id: string; version: number; tasks: TaskView[] } | null;
  run: { id: string; state: string; stage: Stage; tasks: TaskView[]; events: Array<Record<string, unknown>> } | null;
  delivery: { release_id: string | null; files: string[]; manifest: Record<string, unknown> } | null;
}
