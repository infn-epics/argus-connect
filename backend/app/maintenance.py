"""The daily job (`python -m app.maintenance`): what is past its time goes.

* messages older than their channel's retention, with their files, revisions, reactions and notifications; a thread goes
  as a whole, a time after its last reply;
* files uploaded and never sent, after a day, and files on the disk that no row knows, after two;
* read notifications after 90 days, and audit entries after CONNECT_AUDIT_DAYS (default 730).

Announcements stay as long as one of their messages does.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, or_, select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, engine
from app.models import Attachment, AuditEntry, Broadcast, BroadcastTarget, Channel, LinkCode, Message, Notification, now
from app.storage import store

log = logging.getLogger("connect.maintenance")
BATCH = 500
LOCK = 727274002


def purge_messages(db: Session) -> int:
    removed = 0
    for channel_id, days in db.execute(select(Channel.id, Channel.retention_days)).all():
        days = settings.retention_days if days is None else days
        if not days:
            continue
        before = now() - timedelta(days=days)
        while True:
            channel = db.scalar(select(Channel).where(Channel.id == channel_id).with_for_update().execution_options(populate_existing=True))
            # Whole threads: a root and its replies, when the last of them is old enough.
            roots = db.execute(select(Message.id, Message.seq).where(
                Message.channel_id == channel_id, Message.thread_id.is_(None), Message.created_at < before,
                or_(Message.last_reply_at.is_(None), Message.last_reply_at < before)).order_by(Message.seq).limit(BATCH)).all()
            if not roots:
                db.rollback()
                break
            ids = [i for i, _ in roots]
            ids += list(db.scalars(select(Message.id).where(Message.thread_id.in_(ids))))
            keys = list(db.scalars(select(Attachment.storage_key).where(Attachment.message_id.in_(ids))))
            channel.purged_seq = max(channel.purged_seq, max(s for _, s in roots))
            db.execute(delete(Message).where(Message.id.in_(ids), Message.thread_id.is_not(None)))
            db.execute(delete(Message).where(Message.id.in_(ids)))
            db.commit()
            # After the commit: a file without its row is swept up later, a row without its file is a broken message.
            for key in keys:
                store.remove(key)
            removed += len(ids)
    return removed


def purge_uploads(db: Session) -> int:
    rows = list(db.scalars(select(Attachment).where(Attachment.message_id.is_(None), Attachment.created_at < now() - timedelta(days=1)).limit(5000)))
    for a in rows:
        db.delete(a)
    db.commit()
    for a in rows:
        store.remove(a.storage_key)
    # Of a deleted message the words are gone at once; its files go here.
    gone = list(db.scalars(select(Attachment).join(Message, Message.id == Attachment.message_id).where(Message.deleted_at < now() - timedelta(days=1))))
    for a in gone:
        db.delete(a)
    db.commit()
    for a in gone:
        store.remove(a.storage_key)
    return len(rows) + len(gone)


def sweep_files(db: Session) -> int:
    root, old, removed = Path(settings.attachments_dir), time.time() - 2 * 86400, 0
    for folder in root.glob("[0-9a-f][0-9a-f]"):
        files = [f for f in folder.iterdir() if f.is_file() and f.stat().st_mtime < old]
        known = set(db.scalars(select(Attachment.storage_key).where(Attachment.storage_key.in_([f.stem for f in files])))) if files else set()
        for f in files:
            if f.suffix == ".part" or f.name not in known:
                f.unlink(missing_ok=True)
                removed += 1
    return removed


def run(db: Session) -> dict:
    # One at a time, wherever it was started.
    if not db.scalar(text("select pg_try_advisory_lock(:k)"), {"k": LOCK}):
        return {"skipped": "already running"}
    out = {"messages": purge_messages(db), "uploads": purge_uploads(db), "files": sweep_files(db)}
    db.execute(delete(Broadcast).where(~select(BroadcastTarget.message_id).where(
        BroadcastTarget.broadcast_id == Broadcast.id, BroadcastTarget.message_id.is_not(None)).exists(), Broadcast.created_at < now() - timedelta(days=1)))
    out["notifications"] = db.execute(delete(Notification).where(Notification.read_at < now() - timedelta(days=90))).rowcount
    db.execute(delete(LinkCode).where(LinkCode.expires_at < now()))
    days = int(os.environ.get("CONNECT_AUDIT_DAYS") or 730)
    db.execute(text("set local connect.audit_retention = 'on'"))
    out["audit"] = db.execute(delete(AuditEntry).where(AuditEntry.at < now() - timedelta(days=days))).rowcount if days else 0
    db.commit()
    db.execute(text("select pg_advisory_unlock(:k)"), {"k": LOCK})
    db.commit()
    return out


if __name__ == "__main__":
    from app import logs, wait
    logs.install()
    wait.for_database()
    # On one connection from beginning to end: the lock belongs to it.
    with engine.connect() as connection, SessionLocal(bind=connection) as session:
        log.info("maintenance done", extra=run(session))
