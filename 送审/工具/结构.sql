-- SE-Agent v1 空表结构。仅导入项目索引中列明的送审数据。
PRAGMA user_version=1;
CREATE TABLE projects (
  id          TEXT PRIMARY KEY,
  stage       TEXT NOT NULL DEFAULT 'intake',   -- intake/race/specification/planning/execution/completed
  created_at  TEXT NOT NULL
);
CREATE TABLE requirements (
  project_id  TEXT NOT NULL REFERENCES projects(id),
  version     INTEGER NOT NULL CHECK (version >= 1),
  markdown    TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (project_id, version)
);
CREATE TABLE requirement_items (
  project_id         TEXT NOT NULL,
  requirement_version INTEGER NOT NULL,
  id                 TEXT NOT NULL,
  title              TEXT NOT NULL,
  text               TEXT NOT NULL,
  section            TEXT,
  start_line         INTEGER,
  end_line           INTEGER,
  PRIMARY KEY (project_id, requirement_version, id),
  FOREIGN KEY (project_id, requirement_version)
    REFERENCES requirements(project_id, version)
);
CREATE TABLE drafts (
  project_id          TEXT NOT NULL,
  requirement_version INTEGER NOT NULL,
  id                  TEXT NOT NULL,            -- A / B
  title               TEXT NOT NULL,
  summary             TEXT NOT NULL,
  PRIMARY KEY (project_id, requirement_version, id),
  FOREIGN KEY (project_id, requirement_version)
    REFERENCES requirements(project_id, version)
);
CREATE TABLE evaluations (
  project_id          TEXT NOT NULL,
  requirement_version INTEGER NOT NULL,
  draft_id            TEXT NOT NULL,
  criteria            TEXT NOT NULL,            -- [{criterion,score,reason,claim_ids}]
  PRIMARY KEY (project_id, requirement_version, draft_id),
  FOREIGN KEY (project_id, requirement_version, draft_id)
    REFERENCES drafts(project_id, requirement_version, id)
);
CREATE TABLE specifications (
  project_id          TEXT NOT NULL,
  version             INTEGER NOT NULL CHECK (version >= 1),
  id                  TEXT NOT NULL,
  status              TEXT NOT NULL,            -- draft / confirmed
  requirement_version INTEGER,
  selection           TEXT,                     -- A / B / merge
  markdown            TEXT NOT NULL,
  confirmed_by        TEXT,
  confirmed_at        TEXT,
  PRIMARY KEY (project_id, version)
);
CREATE TABLE spec_decisions (
  project_id   TEXT NOT NULL,
  spec_version INTEGER NOT NULL,
  id           TEXT NOT NULL,                   -- DEC-01
  scope        TEXT,
  choice       TEXT NOT NULL,
  reason       TEXT,
  requirement_ids TEXT NOT NULL DEFAULT '[]',
  draft_ids    TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (project_id, spec_version, id),
  FOREIGN KEY (project_id, spec_version) REFERENCES specifications(project_id, version)
);
CREATE TABLE spec_open_items (
  project_id   TEXT NOT NULL,
  spec_version INTEGER NOT NULL,
  id           TEXT NOT NULL,                   -- OPEN-01
  question     TEXT NOT NULL,
  blocking     INTEGER NOT NULL DEFAULT 1,
  requirement_ids TEXT NOT NULL DEFAULT '[]',
  resolution   TEXT,
  PRIMARY KEY (project_id, spec_version, id),
  FOREIGN KEY (project_id, spec_version) REFERENCES specifications(project_id, version)
);
CREATE TABLE plans (
  project_id   TEXT NOT NULL REFERENCES projects(id),
  id           TEXT NOT NULL,                   -- PLAN-01
  version      INTEGER NOT NULL CHECK (version >= 1),
  spec_id      TEXT NOT NULL,
  spec_version INTEGER NOT NULL,
  base_commit  TEXT,
  max_parallel INTEGER NOT NULL CHECK (max_parallel >= 1),
  created_at   TEXT NOT NULL,
  PRIMARY KEY (project_id, id, version)
);
CREATE TABLE plan_tasks (
  project_id   TEXT NOT NULL,
  plan_id      TEXT NOT NULL,
  plan_version INTEGER NOT NULL,
  position     INTEGER NOT NULL,
  id           TEXT NOT NULL,
  title        TEXT NOT NULL,
  phase        TEXT NOT NULL,
  role         TEXT NOT NULL,
  depends_on   TEXT NOT NULL DEFAULT '[]',
  write_paths  TEXT NOT NULL DEFAULT '[]',
  outputs      TEXT NOT NULL DEFAULT '[]',
  requirement_ids TEXT NOT NULL DEFAULT '[]',
  decision_ids    TEXT NOT NULL DEFAULT '[]',
  open_item_ids   TEXT NOT NULL DEFAULT '[]',
  estimate_seconds     INTEGER,
  review_required      INTEGER NOT NULL DEFAULT 0,
  completion_condition TEXT NOT NULL,
  PRIMARY KEY (project_id, plan_id, plan_version, id),
  FOREIGN KEY (project_id, plan_id, plan_version)
    REFERENCES plans(project_id, id, version)
);
CREATE TABLE runs (
  id               TEXT PRIMARY KEY,            -- RUN-01
  project_id       TEXT NOT NULL REFERENCES projects(id),
  plan_id          TEXT NOT NULL,
  plan_version     INTEGER NOT NULL,
  mode             TEXT NOT NULL DEFAULT 'manual',   -- auto / manual
  dispatch         TEXT NOT NULL DEFAULT 'active',   -- active / paused
  state            TEXT NOT NULL DEFAULT 'active',   -- active / completed / stopped
  revision         INTEGER NOT NULL DEFAULT 1,
  started_at       TEXT NOT NULL,
  ended_at         TEXT,
  latest_event_seq INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (project_id, plan_id, plan_version)
    REFERENCES plans(project_id, id, version)
);
CREATE UNIQUE INDEX runs_one_active
  ON runs(project_id) WHERE state = 'active';
CREATE TABLE run_tasks (
  run_id           TEXT NOT NULL REFERENCES runs(id),
  task_id          TEXT NOT NULL,
  state            TEXT NOT NULL DEFAULT 'waiting',
  blockers         TEXT NOT NULL DEFAULT '[]',
  missing_input_ids TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (run_id, task_id)
);
CREATE TABLE dispatch_queue (
  run_id   TEXT NOT NULL REFERENCES runs(id),
  task_id  TEXT NOT NULL,
  position INTEGER NOT NULL,
  PRIMARY KEY (run_id, task_id)
);
CREATE TABLE attempts (
  id          TEXT PRIMARY KEY,                 -- T2.1
  run_id      TEXT NOT NULL REFERENCES runs(id),
  task_id     TEXT NOT NULL,
  number      INTEGER NOT NULL CHECK (number >= 1),
  state       TEXT NOT NULL,                    -- running/succeeded/failed/input_required
  worker_id   TEXT,
  lease_until TEXT,
  created_at  TEXT NOT NULL,
  started_at  TEXT,
  ended_at    TEXT,
  error       TEXT,
  input_refs  TEXT NOT NULL DEFAULT '[]',
  report_hash TEXT,
  provider    TEXT,
  model       TEXT,
  usage       TEXT,
  checkout_commit TEXT,
  UNIQUE (run_id, task_id, number),
  FOREIGN KEY (run_id, task_id) REFERENCES run_tasks(run_id, task_id)
);
CREATE TABLE attempt_validation (
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
  checks TEXT NOT NULL
);
CREATE TABLE artifacts (
  id             TEXT NOT NULL,                 -- ART-T2-OUT-01, stable across versions
  run_id         TEXT NOT NULL REFERENCES runs(id),
  task_id        TEXT NOT NULL,
  attempt_id     TEXT,
  output_id      TEXT NOT NULL,
  version        INTEGER NOT NULL CHECK (version >= 1),
  based_on_version INTEGER,
  kind           TEXT NOT NULL,                 -- git_commit / text
  origin         TEXT NOT NULL,                 -- agent / human / reused
  status         TEXT NOT NULL,                 -- draft / approved / rejected / superseded
  commit_sha     TEXT,
  changed_paths  TEXT NOT NULL DEFAULT '[]',
  content        TEXT,
  created_at     TEXT NOT NULL,
  PRIMARY KEY (id, version),
  UNIQUE (run_id, task_id, output_id, version)
);
CREATE TABLE input_submissions (
  run_id       TEXT NOT NULL REFERENCES runs(id),
  task_id      TEXT NOT NULL,
  item_id      TEXT NOT NULL,
  value        TEXT NOT NULL,
  submitted_by TEXT,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (run_id, task_id, item_id)
);
CREATE TABLE findings (
  run_id     TEXT NOT NULL REFERENCES runs(id),
  code       TEXT NOT NULL,
  ref_id     TEXT NOT NULL,
  stage      TEXT,
  severity   TEXT NOT NULL,                     -- info / warning / error
  summary    TEXT NOT NULL,
  evidence_refs     TEXT NOT NULL DEFAULT '[]',
  affected_task_ids TEXT NOT NULL DEFAULT '[]',
  suggested_action  TEXT,
  PRIMARY KEY (run_id, code, ref_id)
);
CREATE TABLE review_records (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id            TEXT NOT NULL REFERENCES runs(id),
  task_id           TEXT NOT NULL,
  decision          TEXT NOT NULL,              -- approve / revise / reject
  expected_versions TEXT NOT NULL DEFAULT '{}',
  approved_versions TEXT NOT NULL DEFAULT '{}',
  note              TEXT NOT NULL DEFAULT '',
  actor_id          TEXT NOT NULL,
  created_at        TEXT NOT NULL
);
CREATE TABLE events (
  run_id     TEXT NOT NULL REFERENCES runs(id),
  seq        INTEGER NOT NULL,
  type       TEXT NOT NULL,
  task_id    TEXT,
  attempt_id TEXT,
  created_at TEXT NOT NULL,
  payload    TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (run_id, seq)
);
CREATE TABLE idempotency (
  scope        TEXT NOT NULL,                   -- project id, or project collection
  method       TEXT NOT NULL,
  path         TEXT NOT NULL,
  actor_id     TEXT NOT NULL,
  key          TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  status       INTEGER NOT NULL,
  body         TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (scope, method, path, actor_id, key)
);
CREATE TABLE agents (
  agent_id   TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  duty       TEXT,
  domain_tags TEXT NOT NULL DEFAULT '[]',
  focus      TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE project_members (
  project_id TEXT NOT NULL REFERENCES projects(id),
  agent_id   TEXT NOT NULL REFERENCES agents(agent_id),
  group_id   TEXT,
  duty       TEXT,
  phases     TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (project_id, agent_id)
);
CREATE TABLE messages (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id      TEXT NOT NULL REFERENCES projects(id),
  conversation_id TEXT NOT NULL,
  sender          TEXT NOT NULL,
  phase           TEXT,
  body            TEXT NOT NULL,
  created_at      TEXT NOT NULL
);
CREATE TABLE issues (
  project_id  TEXT NOT NULL REFERENCES projects(id),
  id          TEXT NOT NULL,
  title       TEXT NOT NULL,
  state       TEXT NOT NULL DEFAULT 'open',
  spec_version INTEGER,
  resolution  TEXT,
  PRIMARY KEY (project_id, id)
);
CREATE TABLE project_cases (
  case_id      TEXT PRIMARY KEY,
  source_project TEXT,
  case_type    TEXT NOT NULL,                   -- real / classroom / external
  constraints  TEXT,
  tradeoffs    TEXT,
  reached_stage TEXT,
  result_state TEXT
);
CREATE TABLE experiences (
  experience_id TEXT NOT NULL,
  version       INTEGER NOT NULL DEFAULT 1,
  domain        TEXT NOT NULL,
  symptom       TEXT NOT NULL,
  trigger       TEXT NOT NULL,
  check_stage   TEXT,
  correction    TEXT NOT NULL,
  pass_condition TEXT NOT NULL,
  scope         TEXT,
  exceptions    TEXT,
  publish_state TEXT NOT NULL DEFAULT 'candidate',  -- candidate/published/review/retired
  evidence_state TEXT NOT NULL DEFAULT 'pending',   -- pending/simulated/walkthrough/pilot/production
  PRIMARY KEY (experience_id, version)
);
CREATE TABLE experience_tags (
  experience_id TEXT NOT NULL,
  version       INTEGER NOT NULL,
  tag_type      TEXT NOT NULL,
  tag           TEXT NOT NULL,
  PRIMARY KEY (experience_id, version, tag_type, tag),
  FOREIGN KEY (experience_id, version) REFERENCES experiences(experience_id, version)
);
CREATE TABLE tag_aliases (
  domain   TEXT NOT NULL,
  tag_type TEXT NOT NULL,
  alias    TEXT NOT NULL,
  tag      TEXT NOT NULL,
  PRIMARY KEY (domain, tag_type, alias)
);
CREATE TABLE experience_keywords (
  experience_id TEXT NOT NULL,
  version       INTEGER NOT NULL,
  phrase        TEXT NOT NULL,
  PRIMARY KEY (experience_id, version, phrase),
  FOREIGN KEY (experience_id, version) REFERENCES experiences(experience_id, version)
);
CREATE TABLE memory_sources (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  experience_id TEXT NOT NULL,
  version       INTEGER NOT NULL,
  source_id     TEXT NOT NULL,
  source_version INTEGER,
  source_project TEXT,
  stance        TEXT NOT NULL DEFAULT 'support',   -- support / counter
  source_access TEXT,
  FOREIGN KEY (experience_id, version) REFERENCES experiences(experience_id, version)
);
CREATE TABLE checkpoints (
  run_id     TEXT NOT NULL REFERENCES runs(id),
  phase      TEXT NOT NULL,
  progress   TEXT NOT NULL DEFAULT '{}',
  pending    TEXT NOT NULL DEFAULT '[]',
  conversations TEXT NOT NULL DEFAULT '{}',
  memory_versions TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (run_id, phase)
);
CREATE TABLE memory_usage (
  run_id        TEXT NOT NULL,
  agent_id      TEXT NOT NULL,
  experience_id TEXT NOT NULL,
  version       INTEGER NOT NULL,
  decision      TEXT,                            -- adopted / declined
  reason        TEXT,
  verify_project TEXT,
  expected      TEXT,
  observed      TEXT,
  evidence      TEXT,
  created_at    TEXT NOT NULL,
  PRIMARY KEY (run_id, agent_id, experience_id, version)
);
CREATE TABLE dm_members(project TEXT, agent TEXT, group_id TEXT,
          PRIMARY KEY(project,agent));
CREATE TABLE dm_records(id TEXT, version INTEGER, kind TEXT,
          project TEXT, owner TEXT, group_id TEXT, visibility TEXT, body TEXT,
          PRIMARY KEY(id,version));
CREATE TABLE dm_baselines(project TEXT PRIMARY KEY, refs TEXT);
CREATE TABLE dm_aliases(domain TEXT, alias TEXT, tag TEXT,
          PRIMARY KEY(domain,alias,tag));
CREATE TABLE dm_checkpoints(project TEXT, run TEXT, revision INTEGER,
          body TEXT, PRIMARY KEY(project,run));
CREATE TABLE dm_usage(project TEXT, run TEXT, agent TEXT,
          record_id TEXT, version INTEGER, body TEXT, created_at TEXT);
CREATE TABLE dm_roles(project TEXT,agent TEXT,role TEXT,
          PRIMARY KEY(project,agent));
CREATE TABLE dm_status(id TEXT,version INTEGER,state TEXT,
          PRIMARY KEY(id,version), FOREIGN KEY(id,version) REFERENCES dm_records(id,version));
CREATE TABLE dm_revoked(id TEXT PRIMARY KEY,reason TEXT);
CREATE TABLE dm_audit(seq INTEGER PRIMARY KEY,project TEXT,
          actor TEXT,action TEXT,body TEXT,created_at TEXT);
CREATE TABLE dm_operations(project TEXT,key TEXT,digest TEXT,result TEXT,
          PRIMARY KEY(project,key));
CREATE TABLE dm_checks(project TEXT,run TEXT,id TEXT,version INTEGER,
          state TEXT,note TEXT,PRIMARY KEY(project,run,id,version));
CREATE INDEX dm_records_project ON dm_records(project,kind);
CREATE INDEX dm_usage_ref ON dm_usage(record_id,version);
CREATE INDEX dm_audit_project ON dm_audit(project,seq);
CREATE TABLE outcome_plans(
 project TEXT, plan TEXT, version INTEGER, settings TEXT NOT NULL,
 PRIMARY KEY(project,plan,version));
CREATE TABLE outcome_runs(
 run TEXT PRIMARY KEY REFERENCES runs(id), settings TEXT NOT NULL,
 calls INTEGER NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0,
 stop_reason TEXT NOT NULL DEFAULT '');
CREATE TABLE outcome_attempts(
 attempt TEXT PRIMARY KEY REFERENCES attempts(id), run TEXT, task TEXT,
 stamp TEXT, data TEXT NOT NULL);
CREATE INDEX outcome_attempt_lookup ON outcome_attempts(run,task);
CREATE TABLE outcome_points(
 id TEXT PRIMARY KEY, run TEXT, task TEXT, attempt TEXT REFERENCES attempts(id),
 stamp TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, created REAL,
 identity TEXT NOT NULL, UNIQUE(attempt,identity));
CREATE INDEX outcome_points_scope ON outcome_points(run,task,created);
CREATE TABLE outcome_interventions(
 run TEXT, origin TEXT, request TEXT, task TEXT, kind TEXT, created REAL,
 PRIMARY KEY(run,origin,request));
CREATE TABLE outcome_observation(
 run TEXT PRIMARY KEY REFERENCES outcome_runs(run), recorded INTEGER NOT NULL DEFAULT 0);
CREATE INDEX outcome_parked_by_run ON events(run_id) WHERE type='repair.withdrawn';
CREATE TABLE outcome_commands(
 run TEXT,request_id TEXT,digest TEXT NOT NULL,result TEXT,PRIMARY KEY(run,request_id));
CREATE TABLE outcome_actions(
 run TEXT, request_id TEXT, task TEXT, intent TEXT, owner TEXT,
 payload TEXT, state TEXT, attempt TEXT, created REAL,
 PRIMARY KEY(run,request_id));
CREATE INDEX outcome_action_lookup ON outcome_actions(run,task,state);
CREATE TABLE outcome_failures(
 run TEXT, task TEXT, fingerprint TEXT, solution TEXT, created REAL,
 PRIMARY KEY(run,task,fingerprint,solution));
CREATE TABLE outcome_journal(
 seq INTEGER PRIMARY KEY, run TEXT, task TEXT, attempt TEXT,
 kind TEXT, body TEXT, created REAL);
CREATE INDEX outcome_journal_lookup ON outcome_journal(run,task,seq);
CREATE INDEX outcome_journal_by_attempt ON outcome_journal(attempt,kind);
CREATE TABLE outcome_trials(
 id TEXT PRIMARY KEY, run TEXT NOT NULL, task TEXT NOT NULL, parent TEXT NOT NULL REFERENCES attempts(id),
 identity TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL, created REAL, updated REAL,
 UNIQUE(run,task,identity));
CREATE INDEX outcome_trials_parent ON outcome_trials(run,task,parent,state);
CREATE TABLE outcome_followups(
 run TEXT, task TEXT, attempt TEXT, origin TEXT, uid TEXT, prompt INTEGER, plan INTEGER, receipt INTEGER,
 check_id TEXT, revision TEXT, status TEXT, PRIMARY KEY(run,task,origin,uid,receipt));
CREATE TABLE outcome_chat_receipts(
 run TEXT, request TEXT, signature TEXT NOT NULL, kind TEXT, state TEXT, created REAL,
 PRIMARY KEY(run,request));
CREATE TABLE outcome_coverage(
 job TEXT PRIMARY KEY, started REAL NOT NULL, run TEXT UNIQUE, pending INTEGER NOT NULL DEFAULT 0);
CREATE TABLE outcome_observations(
 run TEXT, task TEXT, seq INTEGER PRIMARY KEY, kind TEXT, calls INTEGER, fingerprint TEXT);
CREATE INDEX outcome_observations_by_run ON outcome_observations(run,task,seq);
CREATE TABLE studio_art(
 job TEXT NOT NULL, digest TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(job,digest));
CREATE TABLE studio_skill_notes(
 project TEXT NOT NULL, skill TEXT NOT NULL, job TEXT NOT NULL, label TEXT NOT NULL,
 result TEXT NOT NULL, PRIMARY KEY(project,skill));
CREATE TABLE studio_documents(
 job TEXT NOT NULL, revision INTEGER NOT NULL, binding TEXT NOT NULL, spec INTEGER NOT NULL,
 phase INTEGER NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL, author TEXT NOT NULL,
 reason TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(job,revision));
CREATE INDEX studio_documents_lookup ON studio_documents(job,binding,kind,revision);
CREATE TABLE studio_preferences(
 owner TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE studio_cost_entries(
 job TEXT NOT NULL, uid TEXT NOT NULL, provider TEXT NOT NULL, amount TEXT NOT NULL,
 note TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(job,uid));
CREATE TABLE studio_run_reviews(
 run TEXT, uid TEXT, task TEXT, data TEXT, created TEXT NOT NULL, PRIMARY KEY(run,uid));
CREATE TABLE studio_material(
 project TEXT NOT NULL, hash TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(project,hash));
CREATE TABLE studio_contexts(
 seq INTEGER PRIMARY KEY REFERENCES outcome_journal(seq) ON DELETE CASCADE,
 run TEXT NOT NULL, task TEXT NOT NULL, project TEXT NOT NULL, manifest TEXT NOT NULL, reads TEXT NOT NULL DEFAULT '[]');
CREATE INDEX studio_contexts_lookup ON studio_contexts(run,task,seq);
CREATE TABLE studio_lessons(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, family TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL,
 guidance TEXT NOT NULL, evidence TEXT NOT NULL, source_attempt TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL, tested REAL NOT NULL);
CREATE INDEX studio_lessons_lookup ON studio_lessons(project,family,state);
CREATE TABLE studio_lesson_history(
 id TEXT NOT NULL, version INTEGER NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL,
 PRIMARY KEY(id,version));
CREATE TABLE studio_lesson_uses(
 seq INTEGER NOT NULL REFERENCES outcome_journal(seq) ON DELETE CASCADE, id TEXT NOT NULL,
 version INTEGER NOT NULL, reason TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'presented',
 PRIMARY KEY(seq,id));
CREATE INDEX studio_lesson_uses_by_lesson ON studio_lesson_uses(id,seq);
CREATE TABLE studio_shared_lessons(
 token TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, version INTEGER NOT NULL, guidance TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE studio_lesson_preferences(
 project TEXT PRIMARY KEY, shared INTEGER NOT NULL DEFAULT 0);
CREATE TABLE studio_decisions(
 run TEXT NOT NULL, uid TEXT NOT NULL, task TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL,
 created REAL NOT NULL, PRIMARY KEY(run,uid));
CREATE INDEX studio_open_decisions ON studio_decisions(run,task,state);
CREATE TABLE studio_lesson_skips(
 project TEXT NOT NULL, token TEXT NOT NULL, PRIMARY KEY(project,token));
CREATE TABLE workspace_reviews (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE model_requests (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, attempt_id TEXT, stage TEXT NOT NULL,
        response_id TEXT, http_status INTEGER, elapsed_ms INTEGER NOT NULL,
        finish_reason TEXT, completed INTEGER);
CREATE INDEX model_requests_scope ON model_requests(scope,stage);
CREATE TABLE worker_checkpoints (
        attempt_id TEXT NOT NULL REFERENCES attempts(id), slot TEXT NOT NULL,
        fingerprint TEXT NOT NULL, content TEXT NOT NULL,
        PRIMARY KEY (attempt_id, slot));
CREATE TABLE workspace_targets (project_id TEXT PRIMARY KEY, path TEXT NOT NULL, repo TEXT UNIQUE);
CREATE TABLE workspace_takeovers (project_id TEXT PRIMARY KEY, baseline TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE TABLE workspace_model_budgets (project_id TEXT PRIMARY KEY, budget REAL NOT NULL);
CREATE TABLE workspace_releases (project_id TEXT NOT NULL, run_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(project_id, run_id));
CREATE TABLE release_receipts(
 project_id TEXT, release_id TEXT, run_id TEXT, payload TEXT,
 PRIMARY KEY(project_id,release_id));
CREATE TABLE release_intent(
 project_id TEXT, release_id TEXT, run_id TEXT, commit_sha TEXT, phase TEXT, payload TEXT,
 PRIMARY KEY(project_id,release_id));
CREATE TABLE workspace_profiles (
            project_id TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(project_id, id));
CREATE TABLE workspace_learning (
                project_id TEXT NOT NULL, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL, check_id TEXT NOT NULL, path TEXT NOT NULL,
                state TEXT NOT NULL, rule TEXT, commit_sha TEXT, profile_id TEXT, checked_at TEXT NOT NULL,
                conditions TEXT NOT NULL,
                PRIMARY KEY (run_id, task_id, attempt_id, check_id, path, state));
CREATE INDEX workspace_learning_project ON workspace_learning(project_id, checked_at);
CREATE INDEX workspace_learning_attempt ON workspace_learning(attempt_id);
CREATE TABLE workspace_profile_lessons (
                project_id TEXT NOT NULL, profile_id TEXT NOT NULL, rule TEXT NOT NULL,
                run_id TEXT NOT NULL, task_id TEXT NOT NULL, attempt_id TEXT NOT NULL, commit_sha TEXT NOT NULL,
                recoveries INTEGER NOT NULL, checked_at TEXT NOT NULL,
                PRIMARY KEY (project_id, profile_id, rule));
CREATE TABLE steward_jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE studio_sources(
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL, stage TEXT NOT NULL, task TEXT NOT NULL, run TEXT NOT NULL,
 kind TEXT NOT NULL, recorded REAL NOT NULL, payload TEXT NOT NULL, preview BLOB);
CREATE INDEX studio_sources_job ON studio_sources(job,seq);
CREATE TABLE studio_timeline(
 job TEXT NOT NULL, kind TEXT NOT NULL, position INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(job,kind,position));
CREATE TABLE studio_visual_index(
 job TEXT NOT NULL, project TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job,project));
