"""预设缩略图工坊的数据访问。"""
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
    get_connection, now_iso,
)

def get_preset_asset_setting(key: str) -> dict | None:
    """读取预设素材工坊 JSON 设置。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value_json FROM preset_asset_settings WHERE key = ?", (key,)
        ).fetchone()
    if not row:
        return None
    try:
        value = json.loads(row["value_json"] or "{}")
    except json.JSONDecodeError:
        value = {}
    return value if isinstance(value, dict) else {}


def set_preset_asset_setting(key: str, value: dict) -> None:
    """保存预设素材工坊 JSON 设置。"""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO preset_asset_settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(value or {}, ensure_ascii=False), now_iso()),
        )


def get_preset_asset_settings() -> dict:
    """读取全部预设素材工坊设置。"""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT key, value_json, updated_at FROM preset_asset_settings"
        ).fetchall()
    result: dict[str, dict] = {}
    for row in rows:
        try:
            value = json.loads(row["value_json"] or "{}")
        except json.JSONDecodeError:
            value = {}
        result[str(row["key"])] = {
            "value": value if isinstance(value, dict) else {},
            "updated_at": row["updated_at"],
        }
    return result


def insert_preset_asset_source(
    preset_type: str,
    preset_id: str,
    revision: int,
    source_kind: str,
    managed_path: str,
    mime_type: str,
    width: int,
    height: int,
    sha256: str,
    active: bool = True,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO preset_asset_sources (
                preset_type, preset_id, revision, source_kind, managed_path,
                mime_type, width, height, sha256, active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preset_type,
                preset_id,
                int(revision),
                source_kind,
                managed_path,
                mime_type,
                int(width),
                int(height),
                sha256,
                1 if active else 0,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def _preset_asset_source_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["active"] = bool(item.get("active"))
    return item


def get_preset_asset_source(source_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM preset_asset_sources WHERE id = ?", (source_id,)
        ).fetchone()
    return _preset_asset_source_row(row) if row else None


def list_preset_asset_sources(
    preset_type: str,
    preset_id: str,
    active_only: bool = False,
    limit: int = 100,
) -> list[dict]:
    query = (
        "SELECT * FROM preset_asset_sources "
        "WHERE preset_type = ? AND preset_id = ?"
    )
    args: list = [preset_type, preset_id]
    if active_only:
        query += " AND active = 1"
    query += " ORDER BY revision DESC, id DESC LIMIT ?"
    args.append(int(limit))
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    return [_preset_asset_source_row(row) for row in rows]


def get_active_preset_asset_source(
    preset_type: str, preset_id: str
) -> dict | None:
    rows = list_preset_asset_sources(
        preset_type, preset_id, active_only=True, limit=1
    )
    return rows[0] if rows else None


def deactivate_preset_asset_sources(preset_type: str, preset_id: str) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE preset_asset_sources SET active = 0
            WHERE preset_type = ? AND preset_id = ?
            """,
            (preset_type, preset_id),
        )


def insert_preset_asset_candidate(
    preset_type: str,
    preset_id: str,
    generation_mode: str,
    status: str,
    params: dict,
    *,
    job_id: str | None = None,
    source_revision_id: int | None = None,
    original_path: str | None = None,
    preview_path: str | None = None,
    thumbnail_path: str | None = None,
    prompt_positive: str = "",
    prompt_negative: str = "",
    template_version: str = "",
    model: str = "",
    loras: list[str] | None = None,
    seed: int | None = None,
    generation_width: int = 0,
    generation_height: int = 0,
    output_width: int = 0,
    output_height: int = 0,
    crop: dict | None = None,
    error: str | None = None,
) -> int:
    timestamp = now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO preset_asset_candidates (
                job_id, preset_type, preset_id, source_revision_id,
                generation_mode, status, original_path, preview_path,
                thumbnail_path, params_json, prompt_positive, prompt_negative,
                template_version, model, loras_json, seed, generation_width,
                generation_height, output_width, output_height, crop_json,
                error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                preset_type,
                preset_id,
                source_revision_id,
                generation_mode,
                status,
                original_path,
                preview_path,
                thumbnail_path,
                json.dumps(params or {}, ensure_ascii=False),
                prompt_positive,
                prompt_negative,
                template_version,
                model,
                json.dumps(loras or [], ensure_ascii=False),
                seed,
                int(generation_width),
                int(generation_height),
                int(output_width),
                int(output_height),
                json.dumps(crop or {}, ensure_ascii=False),
                error,
                timestamp,
                timestamp,
            ),
        )
        return int(cursor.lastrowid)


def _preset_asset_candidate_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    for source, target, fallback in (
        ("params_json", "params", {}),
        ("loras_json", "loras", []),
        ("crop_json", "crop", {}),
    ):
        try:
            item[target] = json.loads(item.get(source) or json.dumps(fallback))
        except json.JSONDecodeError:
            item[target] = fallback
        item.pop(source, None)
    return item


def get_preset_asset_candidate(candidate_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM preset_asset_candidates WHERE id = ?", (candidate_id,)
        ).fetchone()
    return _preset_asset_candidate_row(row) if row else None


def list_preset_asset_candidates_by_ids(candidate_ids: list[int]) -> list[dict]:
    """Batch-load candidates without issuing one query per preset."""
    ids = sorted(
        {
            int(candidate_id)
            for candidate_id in candidate_ids
            if int(candidate_id) > 0
        }
    )
    if not ids:
        return []
    placeholders = ", ".join("?" for _ in ids)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM preset_asset_candidates
            WHERE id IN ({placeholders})
            ORDER BY id
            """,
            ids,
        ).fetchall()
    return [_preset_asset_candidate_row(row) for row in rows]


_PRESET_ASSET_CANDIDATE_FIELDS = {
    "job_id",
    "source_revision_id",
    "generation_mode",
    "status",
    "original_path",
    "preview_path",
    "thumbnail_path",
    "params_json",
    "prompt_positive",
    "prompt_negative",
    "template_version",
    "model",
    "loras_json",
    "seed",
    "generation_width",
    "generation_height",
    "output_width",
    "output_height",
    "crop_json",
    "error",
}


def update_preset_asset_candidate(candidate_id: int, **changes) -> dict | None:
    safe = {key: value for key, value in changes.items() if key in _PRESET_ASSET_CANDIDATE_FIELDS}
    if safe:
        assignments = ", ".join(f"{key} = ?" for key in safe)
        values = list(safe.values()) + [now_iso(), candidate_id]
        with get_connection() as conn:
            conn.execute(
                f"UPDATE preset_asset_candidates SET {assignments}, updated_at = ? WHERE id = ?",
                values,
            )
    return get_preset_asset_candidate(candidate_id)


def list_preset_asset_candidates(
    preset_type: str,
    preset_id: str,
    statuses: list[str] | None = None,
    limit: int = 100,
) -> list[dict]:
    query = (
        "SELECT * FROM preset_asset_candidates "
        "WHERE preset_type = ? AND preset_id = ?"
    )
    args: list = [preset_type, preset_id]
    if statuses:
        placeholders = ", ".join("?" for _ in statuses)
        query += f" AND status IN ({placeholders})"
        args.extend(statuses)
    query += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    return [_preset_asset_candidate_row(row) for row in rows]


def discard_preset_asset_candidates(
    preset_type: str,
    preset_id: str,
) -> tuple[int, int, bool]:
    """Discard every non-adopted candidate unless generation is still active."""
    timestamp = now_iso()
    now_epoch = time.time()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            lease = conn.execute(
                """
                SELECT owner_token FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND expires_at > ?
                """,
                (preset_type, preset_id, now_epoch),
            ).fetchone()
            if lease:
                conn.rollback()
                return 0, 0, True
            active_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM preset_asset_candidates
                    WHERE preset_type = ? AND preset_id = ?
                      AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
                    """,
                    (preset_type, preset_id),
                ).fetchone()[0]
            )
            if active_count:
                conn.rollback()
                return 0, active_count, False
            cursor = conn.execute(
                """
                UPDATE preset_asset_candidates
                SET status = 'discarded', updated_at = ?
                WHERE preset_type = ? AND preset_id = ?
                  AND status NOT IN ('adopted', 'discarded')
                """,
                (timestamp, preset_type, preset_id),
            )
            conn.commit()
            return max(0, int(cursor.rowcount)), 0, False
        except Exception:
            conn.rollback()
            raise


def list_preset_asset_candidates_by_job(job_id: str) -> list[dict]:
    """Return every candidate produced by one preset asset job."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM preset_asset_candidates
            WHERE job_id = ?
            ORDER BY id
            """,
            (job_id,),
        ).fetchall()
    return [_preset_asset_candidate_row(row) for row in rows]


def list_preset_asset_candidate_version_rows() -> list[dict]:
    """Return lightweight candidate version fields for read-only dashboards."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, preset_type, preset_id, status, params_json,
                   template_version, created_at, updated_at
            FROM preset_asset_candidates
            """
        ).fetchall()
    return [dict(row) for row in rows]


def insert_preset_asset_version(
    preset_type: str,
    preset_id: str,
    version: int,
    candidate_id: int | None,
    public_path: str,
    dist_path: str,
    mime_type: str,
    width: int,
    height: int,
    sha256: str,
    active: bool,
) -> int:
    with get_connection() as conn:
        if active:
            conn.execute(
                """
                UPDATE preset_asset_versions SET active = 0
                WHERE preset_type = ? AND preset_id = ?
                """,
                (preset_type, preset_id),
            )
        cursor = conn.execute(
            """
            INSERT INTO preset_asset_versions (
                preset_type, preset_id, version, candidate_id, public_path,
                dist_path, mime_type, width, height, sha256, active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preset_type,
                preset_id,
                int(version),
                candidate_id,
                public_path,
                dist_path,
                mime_type,
                int(width),
                int(height),
                sha256,
                1 if active else 0,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def _preset_asset_version_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["active"] = bool(item.get("active"))
    return item


def get_preset_asset_version(version_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM preset_asset_versions WHERE id = ?", (version_id,)
        ).fetchone()
    return _preset_asset_version_row(row) if row else None


def get_active_preset_asset_version(
    preset_type: str, preset_id: str
) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM preset_asset_versions
            WHERE preset_type = ? AND preset_id = ? AND active = 1
            ORDER BY version DESC LIMIT 1
            """,
            (preset_type, preset_id),
        ).fetchone()
    return _preset_asset_version_row(row) if row else None


def get_preset_asset_version_by_number(
    preset_type: str,
    preset_id: str,
    version: int,
) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM preset_asset_versions
            WHERE preset_type = ? AND preset_id = ? AND version = ?
            """,
            (preset_type, preset_id, int(version)),
        ).fetchone()
    return _preset_asset_version_row(row) if row else None


def list_preset_asset_versions(
    preset_type: str, preset_id: str, limit: int = 100
) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM preset_asset_versions
            WHERE preset_type = ? AND preset_id = ?
            ORDER BY version DESC LIMIT ?
            """,
            (preset_type, preset_id, int(limit)),
        ).fetchall()
    return [_preset_asset_version_row(row) for row in rows]


def list_active_preset_asset_versions(preset_types: list[str]) -> list[dict]:
    """Batch-load active versions for catalog assembly."""
    kinds = [str(item) for item in preset_types if item]
    if not kinds:
        return []
    placeholders = ", ".join("?" for _ in kinds)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM preset_asset_versions
            WHERE active = 1 AND preset_type IN ({placeholders})
            ORDER BY preset_type, preset_id, version DESC, id DESC
            """,
            kinds,
        ).fetchall()
    return [_preset_asset_version_row(row) for row in rows]


def list_active_preset_asset_sources(preset_types: list[str]) -> list[dict]:
    """Batch-load active sources for catalog assembly."""
    kinds = [str(item) for item in preset_types if item]
    if not kinds:
        return []
    placeholders = ", ".join("?" for _ in kinds)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM preset_asset_sources
            WHERE active = 1 AND preset_type IN ({placeholders})
            ORDER BY preset_type, preset_id, revision DESC, id DESC
            """,
            kinds,
        ).fetchall()
    return [_preset_asset_source_row(row) for row in rows]


def summarize_preset_asset_candidates(
    preset_types: list[str],
    statuses: list[str] | None = None,
) -> list[dict]:
    """Aggregate active candidate counts for catalog queries."""
    kinds = [str(item) for item in preset_types if item]
    if not kinds:
        return []
    kind_placeholders = ", ".join("?" for _ in kinds)
    query = f"""
        SELECT
            preset_type,
            preset_id,
            status,
            COUNT(*) AS status_count,
            MAX(updated_at) AS updated_at
        FROM preset_asset_candidates
        WHERE preset_type IN ({kind_placeholders})
    """
    args: list = [*kinds]
    cleaned_statuses = [str(item) for item in statuses or [] if item]
    if cleaned_statuses:
        status_placeholders = ", ".join("?" for _ in cleaned_statuses)
        query += f" AND status IN ({status_placeholders})"
        args.extend(cleaned_statuses)
    query += """
        GROUP BY preset_type, preset_id, status
        ORDER BY preset_type, preset_id, status
    """
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    aggregates: dict[tuple[str, str], dict] = {}
    running_statuses = {"queued", "preparing", "running", "cancel_requested"}
    for row in rows:
        key = (str(row["preset_type"]), str(row["preset_id"]))
        aggregate = aggregates.setdefault(
            key,
            {
                "preset_type": key[0],
                "preset_id": key[1],
                "candidate_count": 0,
                "ready_count": 0,
                "running_count": 0,
                "failed_count": 0,
                "candidate_status_counts": {},
                "updated_at": "",
            },
        )
        status = str(row["status"])
        count = int(row["status_count"] or 0)
        aggregate["candidate_status_counts"][status] = (
            int(aggregate["candidate_status_counts"].get(status) or 0) + count
        )
        aggregate["candidate_count"] += count
        if status == "ready":
            aggregate["ready_count"] += count
        if status in running_statuses:
            aggregate["running_count"] += count
        if status in {"failed", "interrupted"}:
            aggregate["failed_count"] += count
        updated_at = str(row["updated_at"] or "")
        if updated_at > str(aggregate["updated_at"] or ""):
            aggregate["updated_at"] = updated_at
    return list(aggregates.values())


def summarize_preset_asset_job_item_statuses(
    preset_types: list[str],
    statuses: list[str] | None = None,
) -> list[dict]:
    """Aggregate job-item counts by preset for catalog filtering."""
    kinds = [str(item) for item in preset_types if item]
    if not kinds:
        return []
    kind_placeholders = ", ".join("?" for _ in kinds)
    query = f"""
        SELECT
            preset_type,
            preset_id,
            status,
            COUNT(*) AS status_count,
            MAX(updated_at) AS updated_at
        FROM preset_asset_job_items
        WHERE preset_type IN ({kind_placeholders})
    """
    args: list = [*kinds]
    cleaned_statuses = [str(item) for item in statuses or [] if item]
    if cleaned_statuses:
        status_placeholders = ", ".join("?" for _ in cleaned_statuses)
        query += f" AND status IN ({status_placeholders})"
        args.extend(cleaned_statuses)
    query += """
        GROUP BY preset_type, preset_id, status
        ORDER BY preset_type, preset_id, status
    """
    with get_connection() as conn:
        rows = conn.execute(query, args).fetchall()
    aggregates: dict[tuple[str, str], dict] = {}
    for row in rows:
        key = (str(row["preset_type"]), str(row["preset_id"]))
        aggregate = aggregates.setdefault(
            key,
            {
                "preset_type": key[0],
                "preset_id": key[1],
                "task_status_counts": {},
                "task_status_updated_at": "",
            },
        )
        status = str(row["status"])
        count = int(row["status_count"] or 0)
        aggregate["task_status_counts"][status] = (
            int(aggregate["task_status_counts"].get(status) or 0) + count
        )
        updated_at = str(row["updated_at"] or "")
        if updated_at > str(aggregate["task_status_updated_at"] or ""):
            aggregate["task_status_updated_at"] = updated_at
    return list(aggregates.values())


def set_active_preset_asset_version(
    preset_type: str, preset_id: str, version_id: int
) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT id FROM preset_asset_versions
            WHERE id = ? AND preset_type = ? AND preset_id = ?
            """,
            (version_id, preset_type, preset_id),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            """
            UPDATE preset_asset_versions SET active = 0
            WHERE preset_type = ? AND preset_id = ?
            """,
            (preset_type, preset_id),
        )
        conn.execute(
            "UPDATE preset_asset_versions SET active = 1 WHERE id = ?",
            (version_id,),
        )
    return get_active_preset_asset_version(preset_type, preset_id)


def get_preset_asset_write_lease(
    preset_type: str, preset_id: str
) -> dict | None:
    """Return the current formal-asset write lease, including expired rows."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM preset_asset_write_leases
            WHERE preset_type = ? AND preset_id = ?
            """,
            (preset_type, preset_id),
        ).fetchone()
    return dict(row) if row else None


def acquire_preset_asset_write_lease(
    preset_type: str,
    preset_id: str,
    operation: str,
    expected_revision: int,
    owner_token: str,
    *,
    candidate_id: int | None = None,
    target_version_id: int | None = None,
    ttl_seconds: int = 900,
) -> str:
    """Claim one formal-asset write slot with a database-backed lease.

    The lease is acquired before any public/dist file is touched. A different
    process can only take over after the lease expires, and the final commit is
    still guarded by the owner token and the expected active revision.
    """
    if operation not in {"adopt", "rollback"}:
        raise ValueError("unknown preset asset write operation")
    if not owner_token:
        raise ValueError("owner_token is required")
    now_epoch = time.time()
    expires_at = now_epoch + max(1, int(ttl_seconds))
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                DELETE FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND expires_at <= ?
                """,
                (preset_type, preset_id, now_epoch),
            )
            existing = conn.execute(
                """
                SELECT owner_token FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ?
                """,
                (preset_type, preset_id),
            ).fetchone()
            if existing:
                conn.rollback()
                return "busy"

            active = conn.execute(
                """
                SELECT id FROM preset_asset_versions
                WHERE preset_type = ? AND preset_id = ? AND active = 1
                ORDER BY version DESC, id DESC LIMIT 1
                """,
                (preset_type, preset_id),
            ).fetchone()
            current_revision = int(active["id"]) if active else 0
            if current_revision != int(expected_revision):
                conn.rollback()
                return "revision_conflict"

            if operation == "adopt":
                candidate = conn.execute(
                    """
                    SELECT status FROM preset_asset_candidates
                    WHERE id = ? AND preset_type = ? AND preset_id = ?
                    """,
                    (candidate_id, preset_type, preset_id),
                ).fetchone()
                if not candidate or str(candidate["status"]) != "ready":
                    conn.rollback()
                    return "candidate_unavailable"
            else:
                target = conn.execute(
                    """
                    SELECT id FROM preset_asset_versions
                    WHERE id = ? AND preset_type = ? AND preset_id = ?
                    """,
                    (target_version_id, preset_type, preset_id),
                ).fetchone()
                if not target:
                    conn.rollback()
                    return "target_unavailable"

            conn.execute(
                """
                INSERT INTO preset_asset_write_leases (
                    preset_type, preset_id, operation, candidate_id,
                    target_version_id, expected_revision, owner_token,
                    acquired_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    preset_type,
                    preset_id,
                    operation,
                    candidate_id,
                    target_version_id,
                    int(expected_revision),
                    owner_token,
                    now_iso(),
                    expires_at,
                ),
            )
            conn.commit()
            return "acquired"
        except Exception:
            conn.rollback()
            raise


def release_preset_asset_write_lease(
    preset_type: str,
    preset_id: str,
    owner_token: str,
) -> bool:
    """Release a lease only when the caller still owns it."""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            DELETE FROM preset_asset_write_leases
            WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
            """,
            (preset_type, preset_id, owner_token),
        )
        return int(cursor.rowcount) > 0


def renew_preset_asset_write_lease(
    preset_type: str,
    preset_id: str,
    owner_token: str,
    *,
    ttl_seconds: int = 900,
) -> bool:
    """Renew an unexpired lease without reviving an expired ownership claim."""
    now_epoch = time.time()
    expires_at = now_epoch + max(1, int(ttl_seconds))
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """
            UPDATE preset_asset_write_leases
            SET expires_at = ?
            WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
              AND expires_at > ?
            """,
            (
                expires_at,
                preset_type,
                preset_id,
                owner_token,
                now_epoch,
            ),
        )
        conn.commit()
        return int(cursor.rowcount) == 1


def commit_preset_asset_adoption(
    preset_type: str,
    preset_id: str,
    candidate_id: int,
    owner_token: str,
    public_path: str,
    dist_path: str,
    mime_type: str,
    width: int,
    height: int,
    sha256: str,
    expected_version_number: int | None = None,
) -> dict | None:
    """Atomically activate a version, mark its candidate adopted, and audit it."""
    timestamp = now_iso()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            lease = conn.execute(
                """
                SELECT operation, candidate_id, expected_revision
                FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
                """,
                (preset_type, preset_id, owner_token),
            ).fetchone()
            if (
                not lease
                or str(lease["operation"]) != "adopt"
                or int(lease["candidate_id"] or 0) != int(candidate_id)
            ):
                conn.rollback()
                return None

            active = conn.execute(
                """
                SELECT id FROM preset_asset_versions
                WHERE preset_type = ? AND preset_id = ? AND active = 1
                ORDER BY version DESC, id DESC LIMIT 1
                """,
                (preset_type, preset_id),
            ).fetchone()
            current_revision = int(active["id"]) if active else 0
            if current_revision != int(lease["expected_revision"]):
                conn.rollback()
                return None

            candidate = conn.execute(
                """
                SELECT status FROM preset_asset_candidates
                WHERE id = ? AND preset_type = ? AND preset_id = ?
                """,
                (candidate_id, preset_type, preset_id),
            ).fetchone()
            if not candidate or str(candidate["status"]) != "ready":
                conn.rollback()
                return None

            version_number = int(
                conn.execute(
                    """
                    SELECT COALESCE(MAX(version), 0) + 1
                    FROM preset_asset_versions
                    WHERE preset_type = ? AND preset_id = ?
                    """,
                    (preset_type, preset_id),
                ).fetchone()[0]
            )
            if (
                expected_version_number is not None
                and version_number != int(expected_version_number)
            ):
                conn.rollback()
                return None
            conn.execute(
                """
                UPDATE preset_asset_versions SET active = 0
                WHERE preset_type = ? AND preset_id = ?
                """,
                (preset_type, preset_id),
            )
            cursor = conn.execute(
                """
                INSERT INTO preset_asset_versions (
                    preset_type, preset_id, version, candidate_id, public_path,
                    dist_path, mime_type, width, height, sha256, active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    preset_type,
                    preset_id,
                    version_number,
                    candidate_id,
                    public_path,
                    dist_path,
                    mime_type,
                    int(width),
                    int(height),
                    sha256,
                    timestamp,
                ),
            )
            version_id = int(cursor.lastrowid)
            updated = conn.execute(
                """
                UPDATE preset_asset_candidates
                SET status = 'adopted', error = NULL, updated_at = ?
                WHERE id = ? AND status = 'ready'
                """,
                (timestamp, candidate_id),
            )
            if int(updated.rowcount) != 1:
                conn.rollback()
                return None
            conn.execute(
                """
                INSERT INTO preset_asset_audit (
                    event, preset_type, preset_id, candidate_id, job_id,
                    detail_json, created_at
                ) VALUES ('candidate_adopted', ?, ?, ?, NULL, ?, ?)
                """,
                (
                    preset_type,
                    preset_id,
                    candidate_id,
                    json.dumps(
                        {"version_id": version_id, "version": version_number},
                        ensure_ascii=False,
                    ),
                    timestamp,
                ),
            )
            conn.execute(
                """
                DELETE FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
                """,
                (preset_type, preset_id, owner_token),
            )
            conn.commit()
            return {"version_id": version_id, "version": version_number}
        except Exception:
            conn.rollback()
            raise


def commit_preset_asset_rollback(
    preset_type: str,
    preset_id: str,
    target_version_id: int,
    owner_token: str,
) -> bool:
    """Atomically activate an archived version and write its audit record."""
    timestamp = now_iso()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            lease = conn.execute(
                """
                SELECT operation, target_version_id, expected_revision
                FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
                """,
                (preset_type, preset_id, owner_token),
            ).fetchone()
            if (
                not lease
                or str(lease["operation"]) != "rollback"
                or int(lease["target_version_id"] or 0) != int(target_version_id)
            ):
                conn.rollback()
                return False
            active = conn.execute(
                """
                SELECT id FROM preset_asset_versions
                WHERE preset_type = ? AND preset_id = ? AND active = 1
                ORDER BY version DESC, id DESC LIMIT 1
                """,
                (preset_type, preset_id),
            ).fetchone()
            current_revision = int(active["id"]) if active else 0
            if current_revision != int(lease["expected_revision"]):
                conn.rollback()
                return False
            target = conn.execute(
                """
                SELECT id, version, candidate_id
                FROM preset_asset_versions
                WHERE id = ? AND preset_type = ? AND preset_id = ?
                """,
                (target_version_id, preset_type, preset_id),
            ).fetchone()
            if not target:
                conn.rollback()
                return False
            conn.execute(
                """
                UPDATE preset_asset_versions SET active = 0
                WHERE preset_type = ? AND preset_id = ?
                """,
                (preset_type, preset_id),
            )
            conn.execute(
                "UPDATE preset_asset_versions SET active = 1 WHERE id = ?",
                (target_version_id,),
            )
            conn.execute(
                """
                INSERT INTO preset_asset_audit (
                    event, preset_type, preset_id, candidate_id, job_id,
                    detail_json, created_at
                ) VALUES ('version_rolled_back', ?, ?, ?, NULL, ?, ?)
                """,
                (
                    preset_type,
                    preset_id,
                    target["candidate_id"],
                    json.dumps(
                        {
                            "version_id": int(target["id"]),
                            "version": int(target["version"]),
                        },
                        ensure_ascii=False,
                    ),
                    timestamp,
                ),
            )
            conn.execute(
                """
                DELETE FROM preset_asset_write_leases
                WHERE preset_type = ? AND preset_id = ? AND owner_token = ?
                """,
                (preset_type, preset_id, owner_token),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise


def discard_preset_asset_candidate(candidate_id: int) -> bool:
    """Discard a candidate without overwriting a concurrent adoption."""
    now_epoch = time.time()
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            """
            UPDATE preset_asset_candidates
            SET status = 'discarded', updated_at = ?
            WHERE id = ? AND status != 'adopted'
              AND NOT EXISTS (
                  SELECT 1 FROM preset_asset_write_leases AS lease
                  WHERE lease.preset_type = preset_asset_candidates.preset_type
                    AND lease.preset_id = preset_asset_candidates.preset_id
                    AND lease.expires_at > ?
              )
            """,
            (now_iso(), int(candidate_id), now_epoch),
        )
        conn.commit()
        return int(cursor.rowcount) == 1


def create_preset_asset_job(
    job_id: str,
    total: int,
    items: list[dict],
    *,
    idempotency_key: str | None,
    request_hash: str,
    payload: dict | None = None,
) -> dict:
    """Atomically create one workshop job and its idempotency record."""
    timestamp = now_iso()
    payload_json = json.dumps(payload or {}, ensure_ascii=False)
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if idempotency_key:
            existing = conn.execute(
                """
                SELECT job_id, request_hash
                FROM preset_asset_job_requests
                WHERE idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()
            if existing:
                conn.rollback()
                return {
                    "job_id": str(existing["job_id"]),
                    "created": False,
                    "conflict": existing["request_hash"] != request_hash,
                }
        conn.execute(
            """
            INSERT INTO background_jobs (
                job_id, kind, status, total, done, current, error, stop_requested,
                payload, created_at, updated_at, finished_at
            ) VALUES (?, 'preset_asset', 'queued', ?, 0, '等待队列', NULL, 0, ?, ?, ?, NULL)
            """,
            (job_id, int(total), payload_json, timestamp, timestamp),
        )
        for item_index, item in enumerate(items):
            conn.execute(
                """
                INSERT INTO preset_asset_job_items (
                    job_id, item_index, preset_type, preset_id, candidate_id,
                    status, params_json, error, attempt_count, next_retry_at,
                    retry_backoff_seconds, last_error_code, created_at, updated_at
                ) VALUES (?, ?, ?, ?, NULL, 'queued', ?, NULL, 0, NULL, 0, NULL, ?, ?)
                """,
                (
                    job_id,
                    item_index,
                    str(item["preset_type"]),
                    str(item["preset_id"]),
                    json.dumps(item.get("params") or {}, ensure_ascii=False),
                    timestamp,
                    timestamp,
                ),
            )
        if idempotency_key:
            conn.execute(
                """
                INSERT INTO preset_asset_job_requests (
                    job_id, idempotency_key, request_hash, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (job_id, idempotency_key, request_hash, timestamp),
            )
        conn.execute(
            """
            INSERT INTO preset_asset_audit (
                event, preset_type, preset_id, candidate_id, job_id,
                detail_json, created_at
            ) VALUES ('job_created', '', '', NULL, ?, ?, ?)
            """,
            (
                job_id,
                json.dumps(
                    {
                        "items": len(items),
                        "total": int(total),
                        "request_hash": request_hash,
                    },
                    ensure_ascii=False,
                ),
                timestamp,
            ),
        )
        conn.commit()
    return {"job_id": job_id, "created": True, "conflict": False}


def insert_preset_asset_job_item(
    job_id: str,
    item_index: int,
    preset_type: str,
    preset_id: str,
    status: str,
    params: dict,
    candidate_id: int | None = None,
    error: str | None = None,
) -> None:
    timestamp = now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO preset_asset_job_items (
                job_id, item_index, preset_type, preset_id, candidate_id,
                status, params_json, error, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                int(item_index),
                preset_type,
                preset_id,
                candidate_id,
                status,
                json.dumps(params or {}, ensure_ascii=False),
                error,
                timestamp,
                timestamp,
            ),
        )


def update_preset_asset_job_item(
    job_id: str,
    item_index: int,
    **changes,
) -> dict | None:
    safe_fields = {
        "candidate_id",
        "status",
        "params_json",
        "error",
        "attempt_count",
        "next_retry_at",
        "retry_backoff_seconds",
        "last_error_code",
    }
    safe = {key: value for key, value in changes.items() if key in safe_fields}
    if safe:
        assignments = ", ".join(f"{key} = ?" for key in safe)
        values = list(safe.values()) + [now_iso(), job_id, int(item_index)]
        with get_connection() as conn:
            conn.execute(
                f"UPDATE preset_asset_job_items SET {assignments}, updated_at = ? "
                "WHERE job_id = ? AND item_index = ?",
                values,
            )
    return get_preset_asset_job_item(job_id, item_index)


def start_preset_asset_job_item_attempt(
    job_id: str,
    item_index: int,
) -> dict | None:
    """Mark one queued item as running and increment its attempt counter."""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE preset_asset_job_items
            SET status = 'running', error = NULL, next_retry_at = NULL,
                retry_backoff_seconds = 0, last_error_code = NULL,
                attempt_count = attempt_count + 1, updated_at = ?
            WHERE job_id = ? AND item_index = ?
              AND status IN ('queued', 'preparing')
            """,
            (now_iso(), job_id, int(item_index)),
        )
        if cursor.rowcount != 1:
            return None
    return get_preset_asset_job_item(job_id, item_index)


def mark_preset_asset_job_items_interrupted(
    job_id: str,
    item_indexes: set[int],
    reason: str,
) -> int:
    """Mark selected active workshop items as interrupted after restart."""
    indexes = sorted({int(index) for index in item_indexes})
    if not indexes:
        return 0
    placeholders = ", ".join("?" for _ in indexes)
    with get_connection() as conn:
        cursor = conn.execute(
            f"""
            UPDATE preset_asset_job_items
            SET status = 'interrupted', error = ?, updated_at = ?
            WHERE job_id = ? AND item_index IN ({placeholders})
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (reason, now_iso(), job_id, *indexes),
        )
        return int(cursor.rowcount)


def mark_preset_asset_job_active_candidates_interrupted(
    job_id: str,
    reason: str,
) -> int:
    """Mark active candidates belonging to one interrupted workshop job."""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE preset_asset_candidates
            SET status = 'interrupted', error = ?, updated_at = ?
            WHERE job_id = ?
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (reason, now_iso(), job_id),
        )
        return int(cursor.rowcount)


def mark_preset_asset_job_interrupted(job_id: str, reason: str) -> int:
    """Mark one active workshop job and all of its active work as interrupted."""
    timestamp = now_iso()
    with get_connection() as conn:
        jobs = conn.execute(
            """
            UPDATE background_jobs
            SET status = 'interrupted', error = ?, updated_at = ?, finished_at = ?
            WHERE job_id = ? AND kind = 'preset_asset'
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (reason, timestamp, timestamp, job_id),
        )
        candidates = conn.execute(
            """
            UPDATE preset_asset_candidates
            SET status = 'interrupted', error = ?, updated_at = ?
            WHERE job_id = ?
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (reason, timestamp, job_id),
        )
        items = conn.execute(
            """
            UPDATE preset_asset_job_items
            SET status = 'interrupted', error = ?, updated_at = ?
            WHERE job_id = ?
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (reason, timestamp, job_id),
        )
    return max(int(jobs.rowcount), int(candidates.rowcount), int(items.rowcount))


def _preset_asset_job_item_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    try:
        item["params"] = json.loads(item.get("params_json") or "{}")
    except json.JSONDecodeError:
        item["params"] = {}
    return item


def get_preset_asset_job_item(job_id: str, item_index: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM preset_asset_job_items
            WHERE job_id = ? AND item_index = ?
            """,
            (job_id, int(item_index)),
        ).fetchone()
    return _preset_asset_job_item_row(row) if row else None


def list_preset_asset_job_items(job_id: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM preset_asset_job_items
            WHERE job_id = ? ORDER BY item_index
            """,
            (job_id,),
        ).fetchall()
    return [_preset_asset_job_item_row(row) for row in rows]


def mark_interrupted_preset_asset_jobs() -> int:
    """后端重启后把工坊运行中记录标记为中断，不自动恢复 GPU。"""
    timestamp = now_iso()
    with get_connection() as conn:
        jobs = conn.execute(
            """
            UPDATE background_jobs
            SET status = 'interrupted', error = '后端重启中断，任务无法继续',
                updated_at = ?, finished_at = ?
            WHERE kind = 'preset_asset'
              AND status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (timestamp, timestamp),
        )
        candidates = conn.execute(
            """
            UPDATE preset_asset_candidates
            SET status = 'interrupted', error = '后端重启中断，任务无法继续',
                updated_at = ?
            WHERE status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (timestamp,),
        )
        items = conn.execute(
            """
            UPDATE preset_asset_job_items
            SET status = 'interrupted', error = '后端重启中断，任务无法继续',
                updated_at = ?
            WHERE status IN ('queued', 'preparing', 'running', 'cancel_requested')
            """,
            (timestamp,),
        )
    return max(int(jobs.rowcount), int(candidates.rowcount), int(items.rowcount))


def add_preset_asset_audit(
    event: str,
    preset_type: str = "",
    preset_id: str = "",
    candidate_id: int | None = None,
    job_id: str | None = None,
    detail: dict | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO preset_asset_audit (
                event, preset_type, preset_id, candidate_id, job_id,
                detail_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event,
                preset_type,
                preset_id,
                candidate_id,
                job_id,
                json.dumps(detail or {}, ensure_ascii=False),
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def list_preset_asset_audit(
    preset_type: str,
    preset_id: str,
    limit: int = 100,
) -> list[dict]:
    """Return recent workshop audit events for one preset."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM preset_asset_audit
            WHERE preset_type = ? AND preset_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (preset_type, preset_id, int(limit)),
        ).fetchall()
    items: list[dict] = []
    for row in rows:
        item = dict(row)
        try:
            item["detail"] = json.loads(item.get("detail_json") or "{}")
        except json.JSONDecodeError:
            item["detail"] = {}
        item.pop("detail_json", None)
        items.append(item)
    return items


def summarize_preset_asset_audit_events() -> dict[str, int]:
    """Count workshop audit event types without loading their details."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT event, COUNT(*) AS event_count
            FROM preset_asset_audit
            GROUP BY event
            ORDER BY event
            """
        ).fetchall()
    return {str(row["event"]): int(row["event_count"] or 0) for row in rows}
