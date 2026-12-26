"""Keep the live project row small without throwing away earlier conversation or events."""

import json

from ..contracts import InvalidReference

WINDOW = {"messages": 70, "events": 80}
PAGE_SIZE = 40


def _last(db, job, kind):
    return db.execute(
        "SELECT COALESCE(MAX(position),0) FROM studio_timeline WHERE job=? AND kind=?", (job, kind)
    ).fetchone()[0]


def compact(db, row):
    """Move overflow in the same transaction as the job save, retaining its original order."""
    for kind, size in WINDOW.items():
        stream = row.get(kind) or []
        if len(stream) <= size:
            continue
        start = _last(db, row["id"], kind)
        db.executemany(
            "INSERT INTO studio_timeline(job,kind,position,payload) VALUES(?,?,?,?)",
            (
                (row["id"], kind, pos, json.dumps(entry, ensure_ascii=False))
                for pos, entry in enumerate(stream[:-size], start + 1)
            ),
        )
        row[kind] = stream[-size:]


def page(db, row, query):
    """An exclusive position stays stable even if messages arrive while the user scrolls."""
    kind = query.get("kind", "events")
    if kind not in WINDOW:
        raise InvalidReference("请选择工作事件或主理人对话。")
    job = row["id"]
    recent = row.get(kind) or []
    available = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='studio_timeline'"
    ).fetchone()
    archived = _last(db, job, kind) if available else 0
    total = archived + len(recent)
    cursor = str(query.get("before", total + 1))
    if not cursor.isdecimal() or len(cursor) > 19 or int(cursor) < 1:
        raise InvalidReference("记录位置无效，请刷新再试。")
    end = min(int(cursor) - 1, total)
    start = max(0, end - PAGE_SIZE)
    entries = recent[max(0, start - archived) : max(0, end - archived)][::-1]
    if archived and start < min(end, archived):
        entries.extend(
            json.loads(rec[0])
            for rec in db.execute(
                "SELECT payload FROM studio_timeline WHERE job=? AND kind=? AND position>? AND position<=? "
                "ORDER BY position DESC",
                (job, kind, start, end),
            )
        )
    return dict(kind=kind, items=entries, total=total, end=end, before=start + 1 if start else None)
