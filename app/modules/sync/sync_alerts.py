"""TST cPanel cron. Never send mail from a POS transaction or include customer data."""
from __future__ import annotations

from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
import os
import re
import sqlite3
import subprocess
import time

from sqlalchemy import text

HOUR = 3_600_000


def collect(db, since, now):
    # Server timestamps only. A probe timeout is not evidence of lost data.
    sources = (
        ("device report", "ops_revision_audit", "event_ms",
         "aggregate_kind='sync_issue_report'"),
        ("conflict or rejection", "ops_replica_log", "processed_ms",
         "result_code IN ('CONFLICT','REJECTED')"),
        ("status check unanswered", "ops_device_commands", "expires_ms",
         "status IN ('PENDING','CLAIMED','EXPIRED') AND parameters_json LIKE '%Console probe branch%'"),
    )
    for reason, table, stamp, condition in sources:
        query = text(f"""SELECT tenant_id, branch_id, MAX({stamp})
            FROM {table} WHERE {stamp} BETWEEN :since AND :now AND {condition}
            GROUP BY tenant_id, branch_id""")
        for tenant, branch, latest in db.execute(query, dict(since=since, now=now)):
            yield (int(tenant), int(branch), reason, int(latest))


def send(recipient, body):
    if not re.fullmatch(r"[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", recipient):
        raise ValueError("Configure a single valid recipient")
    message = EmailMessage()
    message["From"] = "KALLAH Sync <sync@kallah.in>"
    message["To"] = recipient
    message["Subject"] = "[KALLAH TST] Sync check"
    message.set_content(body + "\n\nReview https://admin.kallah.in/tst/sync/\n")
    subprocess.run(["/usr/sbin/sendmail", "-oi", "-t"], input=message.as_bytes(),
                   check=True, timeout=20)


def dispatch(path, events, now, recipient):
    # Serialize overlapping cron runs. Roll back the watermark on mail failure.
    with closing(sqlite3.connect(path, timeout=25)) as state, state:
        state.execute("CREATE TABLE IF NOT EXISTS sent (tenant TEXT, branch TEXT, reason TEXT, "
                      "latest INTEGER, sent_at INTEGER, PRIMARY KEY(tenant,branch,reason))")
        state.execute("BEGIN IMMEDIATE")
        lines = []
        for tenant, branch, reason, stamp in events:
            key = (str(tenant), str(branch), reason)
            previous = state.execute("SELECT latest,sent_at FROM sent WHERE tenant=? AND branch=? AND reason=?",
                                     key).fetchone()
            if previous and (stamp <= previous[0] or now - previous[1] < HOUR):
                continue
            lines.append(f"Tenant {tenant} / Branch {branch} - {reason}")
            state.execute("INSERT OR REPLACE INTO sent VALUES (?,?,?,?,?)", (*key, stamp, now))
        if lines:
            send(recipient, "\n".join(lines))
        return len(lines)


def deliver(recipient, *, test=False):
    from app.core.database import current_db_env, get_engine
    if os.getenv("KALLAH_DEPLOY_ENV") != "tst" or current_db_env() != "tst":
        raise RuntimeError("TST hosting only")
    now = time.time_ns() // 1_000_000
    with get_engine().connect() as db:
        if db.execute(text("SELECT DATABASE()")).scalar_one() != "dnatechy_kallah_tst":
            raise RuntimeError("Unexpected TST database")
        events = list(collect(db, now - 24 * HOUR, now))
    directory = Path.home() / ".kallah-private" / "sync-alerts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise RuntimeError("Expected private alerts directory")
    if test:
        send(recipient, "Test message. TST sync alert queries passed.")
        print("TST_ALERT_TEST_SUBMITTED")
        return
    count = dispatch(directory / "tst.sqlite3", events, now, recipient)
    if count:
        print("TST_ALERTS_SUBMITTED", count)
