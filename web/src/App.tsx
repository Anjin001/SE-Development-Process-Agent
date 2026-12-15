import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { NavLink, Navigate, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { createProject, fetchProject, fetchProjects } from "./api";
import { PlanGraph } from "./components/PlanGraph";
import type { ProjectDetail, TaskView } from "./types";

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark">SE</span><div><strong>SE-Agent</strong><small>v2 工作台</small></div></div>
        <nav>
          <NavLink to="/" end>项目</NavLink>
          <NavLink to="/projects/demo-g01">当前项目</NavLink>
          <NavLink to="/projects/demo-g01?tab=plan">计划</NavLink>
          <NavLink to="/projects/demo-g01?tab=run">运行</NavLink>
          <NavLink to="/projects/demo-g01?tab=delivery">交付</NavLink>
        </nav>
        <div className="sidebar-foot">Aider + DeepSeek<br />LangGraph v2</div>
      </aside>
      <main className="main">{children}</main>
    </div>
  );
}

function ProjectList() {
  const { data = [], isLoading } = useQuery({ queryKey: ["projects"], queryFn: fetchProjects });
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [markdown, setMarkdown] = useState("");
  const [gates, setGates] = useState<string[]>(["spec", "plan", "verification", "delivery"]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!markdown.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      const project = await createProject(markdown, gates);
      navigate(`/projects/${project.id}`);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "创建失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Shell>
      <header className="page-head">
        <div><p className="kicker">PROJECTS</p><h1>项目</h1></div>
        <button className="primary" onClick={() => setOpen((value) => !value)}>新建需求</button>
      </header>
      {open && (
        <form className="create-form" onSubmit={submit}>
          <textarea value={markdown} onChange={(event) => setMarkdown(event.target.value)}
                    placeholder="描述你要交付的软件，例如：做一个单文件静态待办页…" rows={5} autoFocus />
          <div className="gates">
            {[["spec","方案确认"],["plan","开工确认"],["verification","集成验收"],["delivery","交付确认"]].map(([key,label]) => (
              <label key={key}><input type="checkbox" checked={gates.includes(key)}
                onChange={(event) => setGates((current) => event.target.checked
                  ? [...current, key] : current.filter((item) => item !== key))} /> {label}</label>
            ))}
          </div>
          {error && <p className="error">{error}</p>}
          <div className="form-actions">
            <button type="button" className="ghost" onClick={() => setOpen(false)}>取消</button>
            <button type="submit" className="primary" disabled={busy || !markdown.trim()}>{busy ? "创建中…" : "开始"}</button>
          </div>
        </form>
      )}
      {isLoading ? <p className="muted">加载中…</p> : (
        <div className="project-grid">
          {data.map((project) => (
            <NavLink className="project-card" key={project.id} to={`/projects/${project.id}`}>
              <div className="project-top"><span className={`pill ${project.status}`}>{project.status}</span><span className="muted">{project.stage}</span></div>
              <h2>{project.title}</h2>
              <p className="muted">{project.activity}</p>
              <div className="project-foot"><code>{project.id}</code><span>{project.updated_at}</span></div>
            </NavLink>
          ))}
        </div>
      )}
    </Shell>
  );
}

function TaskTable({ tasks }: { tasks: TaskView[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>任务</th><th>阶段</th><th>角色</th><th>状态</th><th>产物</th><th>检查</th></tr></thead>
        <tbody>
          {tasks.map((task) => (
            <tr key={task.id}>
              <td><strong>{task.id}</strong> {task.title}</td>
              <td>{task.phase}</td>
              <td>{task.role}</td>
              <td><span className={`pill ${task.state}`}>{task.state}</span></td>
              <td className="mono">{task.outputs.join(", ") || "—"}</td>
              <td>{task.checks.length ? `${task.checks.filter((c) => c.status === "passed").length}/${task.checks.length} 通过` : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ProjectPage() {
  const { id = "" } = useParams();
  const { data, isLoading } = useQuery({ queryKey: ["project", id], queryFn: () => fetchProject(id) });
  if (isLoading || !data) return <Shell><p className="muted">加载中…</p></Shell>;
  const tab = new URLSearchParams(window.location.search).get("tab") ?? "overview";
  return (
    <Shell>
      <header className="page-head">
        <div><p className="kicker">{data.summary.id}</p><h1>{data.summary.title}</h1><p className="muted">{data.requirement}</p></div>
        <span className={`pill ${data.summary.status}`}>{data.summary.status}</span>
      </header>
      <nav className="tabs">
        {["overview", "plan", "run", "delivery"].map((item) => <a key={item} className={tab === item ? "active" : ""} href={`?tab=${item}`}>{item}</a>)}
      </nav>
      {tab === "overview" && <Overview project={data} />}
      {tab === "plan" && (data.plan ? <section className="panel"><div className="panel-head"><div><p className="kicker">PLAN</p><h2>{data.plan.id} v{data.plan.version}</h2></div><span className="pill done">{data.plan.tasks.length} 个任务</span></div><PlanGraph tasks={data.plan.tasks} /><TaskTable tasks={data.plan.tasks} /></section> : <Empty />)}
      {tab === "run" && (data.run ? <section className="panel"><div className="panel-head"><div><p className="kicker">RUN</p><h2>{data.run.id}</h2></div><span className={`pill ${data.run.state}`}>{data.run.state}</span></div><TaskTable tasks={data.run.tasks.length ? data.run.tasks : data.plan?.tasks ?? []} /><div className="events">{data.run.events.map((event, index) => <div key={index} className="event"><code>{String(event.type)}</code><span>{String((event.payload as { message?: string })?.message ?? "")}</span></div>)}</div></section> : <Empty />)}
      {tab === "delivery" && (data.delivery ? <section className="panel"><div className="panel-head"><div><p className="kicker">DELIVERY</p><h2>{data.delivery.release_id ?? "未发布"}</h2></div></div><ul className="files">{data.delivery.files.map((file) => <li key={file}><code>{file}</code></li>)}</ul><pre className="manifest">{JSON.stringify(data.delivery.manifest, null, 2)}</pre></section> : <Empty />)}
    </Shell>
  );
}

function Overview({ project }: { project: ProjectDetail }) {
  const tasks = project.plan?.tasks ?? [];
  const passed = tasks.filter((task) => task.state === "done").length;
  return (
    <div className="overview">
      <section className="stat"><span>阶段</span><strong>{project.summary.stage}</strong></section>
      <section className="stat"><span>任务</span><strong>{passed}/{tasks.length}</strong></section>
      <section className="stat"><span>规格</span><strong>{String((project.spec as { version?: number })?.version ?? "—")}</strong></section>
      <section className="panel wide"><div className="panel-head"><div><p className="kicker">DECISIONS</p><h2>方案决策</h2></div></div><ul>{((project.spec.decisions as Array<{ id: string; choice: string }>) ?? []).map((item) => <li key={item.id}><strong>{item.id}</strong> {item.choice}</li>)}</ul></section>
    </div>
  );
}

function Empty() {
  return <div className="empty">还没有数据</div>;
}

export function App() {
  return (
    <Routes>
      <Route path="/" element={<ProjectList />} />
      <Route path="/projects/:id" element={<ProjectPage />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
