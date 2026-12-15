"""后台任务、任务资源租约与活动事件。"""
from __future__ import annotations

import sqlite3
import json
import time
import uuid
from datetime import datetime, timedelta

import character_presets
import character_prompt_presets
import config
import outfit_sets

from .core import (
    ResourceConflictError, get_connection, now_iso,
)

def save_background_job(job: dict) -> None:
    """写入统一任务注册表（background_jobs）。"""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO background_jobs (
                job_id, kind, status, total, done, current, error, stop_requested,
                payload, resources_json, created_at, updated_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                kind = excluded.kind,
                status = excluded.status,
                total = excluded.total,
                done = excluded.done,
                current = excluded.current,
                error = excluded.error,
                stop_requested = excluded.stop_requested,
                payload = excluded.payload,
                resources_json = excluded.resources_json,
                updated_at = excluded.updated_at,
                finished_at = excluded.finished_at
            """,
            (
                job.get("job_id"),
                job.get("kind"),
                job.get("status"),
                int(job.get("total") or 0),
                int(job.get("done") or 0),
                job.get("current") or "",
                job.get("error"),
                1 if job.get("stop_requested") else 0,
                json.dumps(job.get("payload") or {}, ensure_ascii=False),
                json.dumps(job.get("resources") or [], ensure_ascii=False),
                job.get("created_at"),
                job.get("updated_at"),
                job.get("finished_at"),
            ),
        )


def get_background_job(job_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM background_jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not row:
        return None
    job = dict(row)
    try:
        job["payload"] = json.loads(job["payload"] or "{}")
    except json.JSONDecodeError:
        job["payload"] = {}
    try:
        job["resources"] = json.loads(job.get("resources_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        job["resources"] = []
    job["stop_requested"] = bool(job["stop_requested"])
    return job


def list_background_jobs(
    kind: str | None = None,
    status: str | None = None,
    limit: int | None = None,
) -> list[dict]:
    query = "SELECT * FROM background_jobs"
    clauses: list[str] = []
    args: list = []
    if kind:
        clauses.append("kind = ?")
        args.append(kind)
    if status:
        clauses.append("status = ?")
        args.append(status)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY created_at DESC"
    if limit:
        query += " LIMIT ?"
        args.append(limit)
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        try:
            job["payload"] = json.loads(job["payload"] or "{}")
        except json.JSONDecodeError:
            job["payload"] = {}
        try:
            job["resources"] = json.loads(job.get("resources_json") or "[]")
        except (json.JSONDecodeError, TypeError):
            job["resources"] = []
        job["stop_requested"] = bool(job["stop_requested"])
        jobs.append(job)
    return jobs


def _expire_task_resource_claims(conn: sqlite3.Connection, now_epoch: float) -> int:
    """Release leases whose heartbeat has expired."""
    cursor = conn.execute(
        """
        UPDATE task_resource_claims
        SET released_at = ?, release_reason = 'expired'
        WHERE released_at IS NULL AND expires_at <= ?
        """,
        (now_iso(), now_epoch),
    )
    return int(cursor.rowcount or 0)


def acquire_task_resource_claims(
    job_id: str,
    kind: str,
    resources: list[dict],
    *,
    owner_token: str,
    ttl_seconds: float,
) -> list[dict]:
    """Atomically acquire all requested task resources or raise a conflict."""
    normalized = [
        {"key": str(item.get("key") or ""), "mode": str(item.get("mode") or "")}
        for item in resources
    ]
    if not normalized:
        return []
    now_epoch = time.time()
    expires_at = now_epoch + max(float(ttl_seconds), 1.0)
    timestamp = now_iso()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _expire_task_resource_claims(conn, now_epoch)
        existing_rows = conn.execute(
            """
            SELECT * FROM task_resource_claims
            WHERE job_id = ? AND released_at IS NULL AND expires_at > ?
            """,
            (job_id, now_epoch),
        ).fetchall()
        existing = {str(row["resource_key"]): dict(row) for row in existing_rows}
        conflicts: list[dict] = []
        for requested in normalized:
            key = requested["key"]
            mode = requested["mode"]
            if key in existing:
                continue
            active_rows = conn.execute(
                """
                SELECT * FROM task_resource_claims
                WHERE resource_key = ? AND released_at IS NULL AND expires_at > ?
                ORDER BY acquired_at, id
                """,
                (key, now_epoch),
            ).fetchall()
            conflict = False
            if mode == "exclusive":
                conflict = bool(active_rows)
            elif mode == "shared":
                conflict = any(str(row["mode"]) == "exclusive" for row in active_rows)
            else:
                raise ValueError(f"invalid resource mode: {mode}")
            if conflict:
                conflicts.append(
                    {
                        "resource_key": key,
                        "requested_mode": mode,
                        "claims": [dict(row) for row in active_rows],
                    }
                )
        if conflicts:
            conn.rollback()
            raise ResourceConflictError(conflicts)

        claims: list[dict] = []
        for requested in normalized:
            key = requested["key"]
            mode = requested["mode"]
            if key in existing:
                conn.execute(
                    """
                    UPDATE task_resource_claims
                    SET heartbeat_at = ?, expires_at = ?
                    WHERE id = ?
                    """,
                    (timestamp, expires_at, existing[key]["id"]),
                )
                row = conn.execute(
                    "SELECT * FROM task_resource_claims WHERE id = ?",
                    (existing[key]["id"],),
                ).fetchone()
            else:
                cursor = conn.execute(
                    """
                    INSERT INTO task_resource_claims (
                        resource_key, job_id, kind, mode, owner_token,
                        acquired_at, heartbeat_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (key, job_id, kind, mode, owner_token, timestamp, timestamp, expires_at),
                )
                row = conn.execute(
                    "SELECT * FROM task_resource_claims WHERE id = ?",
                    (cursor.lastrowid,),
                ).fetchone()
            if row is not None:
                claims.append(dict(row))
        conn.commit()
        return claims


def renew_task_resource_claims(
    job_id: str,
    *,
    owner_token: str,
    ttl_seconds: float,
) -> int:
    """Renew all active claims owned by this process for a job."""
    now_epoch = time.time()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE task_resource_claims
            SET heartbeat_at = ?, expires_at = ?
            WHERE job_id = ? AND owner_token = ?
              AND released_at IS NULL AND expires_at > ?
            """,
            (now_iso(), now_epoch + max(float(ttl_seconds), 1.0), job_id, owner_token, now_epoch),
        )
        return int(cursor.rowcount or 0)


def release_task_resource_claims(
    job_id: str,
    *,
    owner_token: str | None = None,
    reason: str = "released",
) -> int:
    """Release active claims for a job, optionally restricted to one owner."""
    clauses = ["job_id = ?", "released_at IS NULL"]
    args: list = [job_id]
    if owner_token is not None:
        clauses.append("owner_token = ?")
        args.append(owner_token)
    with get_connection() as conn:
        cursor = conn.execute(
            f"UPDATE task_resource_claims SET released_at = ?, release_reason = ? WHERE {' AND '.join(clauses)}",
            (now_iso(), reason, *args),
        )
        return int(cursor.rowcount or 0)


def list_task_resource_claims(
    *,
    job_id: str | None = None,
    resource_key: str | None = None,
    active_only: bool = True,
) -> list[dict]:
    query = "SELECT * FROM task_resource_claims"
    clauses: list[str] = []
    args: list = []
    if job_id:
        clauses.append("job_id = ?")
        args.append(job_id)
    if resource_key:
        clauses.append("resource_key = ?")
        args.append(resource_key)
    if active_only:
        clauses.append("released_at IS NULL AND expires_at > ?")
        args.append(time.time())
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY acquired_at DESC, id DESC"
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    return [dict(row) for row in rows]


def list_active_task_resource_claims() -> list[dict]:
    with get_connection() as conn:
        _expire_task_resource_claims(conn, time.time())
        rows = conn.execute(
            """
            SELECT * FROM task_resource_claims
            WHERE released_at IS NULL AND expires_at > ?
            ORDER BY resource_key, acquired_at, id
            """,
            (time.time(),),
        ).fetchall()
    return [dict(row) for row in rows]


def insert_activity_event(
    event_type: str,
    *,
    module: str = "",
    actor_type: str = "system",
    job_id: str | None = None,
    kind: str | None = None,
    severity: str = "info",
    summary: str = "",
    correlation_id: str | None = None,
    payload: dict | None = None,
) -> dict:
    """Append one generic activity/audit event."""
    event = {
        "event_id": uuid.uuid4().hex,
        "occurred_at": now_iso(),
        "event_type": event_type,
        "module": module,
        "actor_type": actor_type,
        "job_id": job_id,
        "kind": kind,
        "severity": severity,
        "summary": summary,
        "correlation_id": correlation_id,
        "payload": payload or {},
    }
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO activity_events (
                event_id, occurred_at, event_type, module, actor_type, job_id,
                kind, severity, summary, correlation_id, payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event["event_id"],
                event["occurred_at"],
                event["event_type"],
                event["module"],
                event["actor_type"],
                event["job_id"],
                event["kind"],
                event["severity"],
                event["summary"],
                event["correlation_id"],
                json.dumps(event["payload"], ensure_ascii=False),
            ),
        )
    return event


def list_activity_events(
    *,
    event_type: str | None = None,
    module: str | None = None,
    job_id: str | None = None,
    kind: str | None = None,
    limit: int = 100,
) -> list[dict]:
    query = "SELECT * FROM activity_events"
    clauses: list[str] = []
    args: list = []
    for column, value in (
        ("event_type", event_type),
        ("module", module),
        ("job_id", job_id),
        ("kind", kind),
    ):
        if value:
            clauses.append(f"{column} = ?")
            args.append(value)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY occurred_at DESC, rowid DESC LIMIT ?"
    args.append(max(1, min(int(limit), 500)))
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    events = []
    for row in rows:
        event = dict(row)
        try:
            event["payload"] = json.loads(event.get("payload") or "{}")
        except json.JSONDecodeError:
            event["payload"] = {}
        events.append(event)
    return events
