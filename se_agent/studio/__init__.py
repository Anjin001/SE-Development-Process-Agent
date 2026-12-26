"""Desktop workflows. Compatible with existing projects and released versions."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS studio_sources(
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL, stage TEXT NOT NULL, task TEXT NOT NULL, run TEXT NOT NULL,
 kind TEXT NOT NULL, recorded REAL NOT NULL, payload TEXT NOT NULL, preview BLOB);
CREATE INDEX IF NOT EXISTS studio_sources_job ON studio_sources(job,seq);
CREATE TABLE IF NOT EXISTS studio_art(
 job TEXT NOT NULL, digest TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(job,digest));
CREATE TABLE IF NOT EXISTS studio_timeline(
 job TEXT NOT NULL, kind TEXT NOT NULL, position INTEGER NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(job,kind,position));
CREATE TABLE IF NOT EXISTS studio_visual_index(
 job TEXT NOT NULL, project TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job,project));
CREATE TABLE IF NOT EXISTS studio_skill_notes(
 project TEXT NOT NULL, skill TEXT NOT NULL, job TEXT NOT NULL, label TEXT NOT NULL,
 result TEXT NOT NULL, PRIMARY KEY(project,skill));
CREATE TABLE IF NOT EXISTS studio_documents(
 job TEXT NOT NULL, revision INTEGER NOT NULL, binding TEXT NOT NULL, spec INTEGER NOT NULL,
 phase INTEGER NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL, author TEXT NOT NULL,
 reason TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(job,revision));
CREATE INDEX IF NOT EXISTS studio_documents_lookup ON studio_documents(job,binding,kind,revision);
CREATE TABLE IF NOT EXISTS studio_preferences(
 owner TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS studio_cost_entries(
 job TEXT NOT NULL, uid TEXT NOT NULL, provider TEXT NOT NULL, amount TEXT NOT NULL,
 note TEXT NOT NULL, created TEXT NOT NULL, PRIMARY KEY(job,uid));
CREATE TABLE IF NOT EXISTS studio_run_reviews(
 run TEXT, uid TEXT, task TEXT, data TEXT, created TEXT NOT NULL, PRIMARY KEY(run,uid));
CREATE TABLE IF NOT EXISTS studio_material(
 project TEXT NOT NULL, hash TEXT NOT NULL, content BLOB NOT NULL, PRIMARY KEY(project,hash));
CREATE TABLE IF NOT EXISTS studio_contexts(
 seq INTEGER PRIMARY KEY REFERENCES outcome_journal(seq) ON DELETE CASCADE,
 run TEXT NOT NULL, task TEXT NOT NULL, project TEXT NOT NULL, manifest TEXT NOT NULL, reads TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS studio_contexts_lookup ON studio_contexts(run,task,seq);
CREATE TABLE IF NOT EXISTS studio_lessons(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, family TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL,
 guidance TEXT NOT NULL, evidence TEXT NOT NULL, source_attempt TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL, tested REAL NOT NULL);
CREATE INDEX IF NOT EXISTS studio_lessons_lookup ON studio_lessons(project,family,state);
CREATE TABLE IF NOT EXISTS studio_lesson_history(
 id TEXT NOT NULL, version INTEGER NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL,
 PRIMARY KEY(id,version));
CREATE TABLE IF NOT EXISTS studio_lesson_uses(
 seq INTEGER NOT NULL REFERENCES outcome_journal(seq) ON DELETE CASCADE, id TEXT NOT NULL,
 version INTEGER NOT NULL, reason TEXT NOT NULL, outcome TEXT NOT NULL DEFAULT 'presented',
 PRIMARY KEY(seq,id));
CREATE INDEX IF NOT EXISTS studio_lesson_uses_by_lesson ON studio_lesson_uses(id,seq);
CREATE TABLE IF NOT EXISTS studio_shared_lessons(
 token TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, version INTEGER NOT NULL, guidance TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS studio_lesson_preferences(
 project TEXT PRIMARY KEY, shared INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS studio_decisions(
 run TEXT NOT NULL, uid TEXT NOT NULL, task TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL,
 created REAL NOT NULL, PRIMARY KEY(run,uid));
CREATE INDEX IF NOT EXISTS studio_open_decisions ON studio_decisions(run,task,state);
CREATE TABLE IF NOT EXISTS studio_lesson_skips(
 project TEXT NOT NULL, token TEXT NOT NULL, PRIMARY KEY(project,token));
"""
