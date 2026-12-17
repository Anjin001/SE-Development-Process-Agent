"""Desktop workflows. Compatible with existing projects and released versions."""

SCHEMA = """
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
"""
