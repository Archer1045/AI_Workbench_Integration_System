"""绘画记录、提示词缓存、提示词集与批次数据。"""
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
    _TABLES, get_connection, now_iso,
)

def insert_draw_start(
    prompt: str,
    prompt_translation: str,
    negative_prompt: str,
    negative_translation: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    model: str,
    lora_anima_turbo: bool,
    lora_high_contrast: bool,
    loras: list[str] | None = None,
    batch_id: str | None = None,
    group_index: int | None = None,
    prompt_document_json: str = "{}",
    edit_mode: str = "generate",
    source_record_id: int | None = None,
    source_image_path: str | None = None,
    mask_image_path: str | None = None,
    masked_prompt: str | None = None,
    inpaint_denoise: float | None = None,
    edit_params_json: str = "{}",
    character_regions_json: str = "[]",
    region_base_strength: float | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO draw_records (
                started_at, batch_id, group_index, prompt, prompt_translation, negative_prompt, negative_translation,
                prompt_document_json, width, height, steps, cfg, loras_json, model,
                lora_anima_turbo, lora_high_contrast, status,
                edit_mode, source_record_id, source_image_path, mask_image_path,
                masked_prompt, inpaint_denoise, edit_params_json,
                character_regions_json, region_base_strength
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                batch_id,
                group_index,
                prompt,
                prompt_translation,
                negative_prompt,
                negative_translation,
                prompt_document_json or "{}",
                width,
                height,
                steps,
                cfg,
                json.dumps([name if name.endswith(".safetensors") else name + ".safetensors" for name in (loras or [])], ensure_ascii=False),
                model,
                1 if lora_anima_turbo else 0,
                1 if lora_high_contrast else 0,
                "running",
                edit_mode,
                source_record_id,
                source_image_path,
                mask_image_path,
                masked_prompt,
                inpaint_denoise,
                edit_params_json or "{}",
                character_regions_json or "[]",
                region_base_strength,
            ),
        )
        return int(cursor.lastrowid)


def finish_draw(
    record_id: int,
    duration_seconds: float,
    image_path: str | None,
    image_url: str | None,
    seed: int | None,
    status: str,
    error: str | None = None,
    review_json: str | None = None,
) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE draw_records
            SET finished_at = ?, duration_seconds = ?, image_path = ?, image_url = ?, seed = ?, status = ?, error = ?, review_json = ?
            WHERE id = ?
            """,
            (
                now_iso(),
                duration_seconds,
                image_path,
                image_url,
                seed,
                status,
                error,
                review_json if review_json is not None else "{}",
                record_id,
            ),
        )


def insert_prompt_record(
    mode: str,
    user_input: str | None,
    image_path: str | None,
    description: str | None,
    prompt_result: str | None,
    model: str,
    status: str,
    started_at: str,
    finished_at: str,
    duration_seconds: float,
    image_hash: str | None = None,
    result_json: str | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO prompt_agent_records (
                started_at, finished_at, duration_seconds, mode, user_input, image_path,
                description, prompt_result, model, status, image_hash, result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                started_at,
                finished_at,
                duration_seconds,
                mode,
                user_input,
                image_path,
                description,
                prompt_result,
                model,
                status,
                image_hash,
                result_json,
            ),
        )
        return int(cursor.lastrowid)


def find_prompt_cache(image_hash: str, mode: str) -> dict | None:
    """按原图 sha256 + 请求模式找最近一次成功结果，用于跳过重复的 LLM 调用。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT result_json FROM prompt_agent_records
            WHERE image_hash = ? AND status = 'success'
              AND result_json IS NOT NULL AND result_json != ''
            ORDER BY id DESC LIMIT 10
            """,
            (image_hash,),
        ).fetchall()
    for row in rows:
        try:
            data = json.loads(row["result_json"])
        except (TypeError, ValueError):
            continue
        if str(data.get("requested_mode") or "") == mode:
            return data
    return None


def _date_clause(kind: str, date_from: str | None, date_to: str | None) -> tuple[str, list]:
    column = "started_at" if kind in ("draw", "prompt") else "created_at"
    clauses = []
    params: list[str] = []
    if date_from:
        clauses.append(f"substr({column}, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append(f"substr({column}, 1, 10) <= ?")
        params.append(date_to)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def query_records(
    kind: str,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = config.QUERY_RECORDS_PAGE_SIZE_DEFAULT,
) -> dict:
    table = _TABLES[kind]
    where, params = _date_clause(kind, date_from, date_to)
    with get_connection() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM {table} {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM {table} {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [dict(row) for row in rows],
    }


def export_records(
    kind: str,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = config.QUERY_RECORD_EXPORT_LIMIT_DEFAULT,
) -> list[dict]:
    table = _TABLES[kind]
    where, params = _date_clause(kind, date_from, date_to)
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM {table} {where} ORDER BY id DESC LIMIT ?",
            params + [limit],
        ).fetchall()
    return [dict(row) for row in rows]


def available_kinds() -> list[str]:
    return list(_TABLES.keys())


def query_prompt_sets(
    keyword: str | None = None,
    prompt_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = 1,
    page_size: int = config.QUERY_PROMPT_SET_PAGE_SIZE_DEFAULT,
) -> dict:
    """按关键词/类型/时间范围分页查询提示词集。"""
    clauses = []
    params: list[str] = []
    if keyword:
        like = f"%{keyword}%"
        clauses.append("(name LIKE ? OR content LIKE ? OR tags LIKE ?)")
        params += [like, like, like]
    if prompt_type:
        clauses.append("type = ?")
        params.append(prompt_type)
    if date_from:
        clauses.append("substr(created_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(created_at, 1, 10) <= ?")
        params.append(date_to)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM prompt_sets {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM prompt_sets {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [dict(row) for row in rows],
    }


def get_prompt_set(prompt_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM prompt_sets WHERE id = ?", (prompt_id,)).fetchone()
    return dict(row) if row else None


def prompt_set_name_exists(name: str, exclude_id: int | None = None) -> bool:
    with get_connection() as conn:
        if exclude_id is None:
            row = conn.execute("SELECT 1 FROM prompt_sets WHERE name = ? LIMIT 1", (name,)).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM prompt_sets WHERE name = ? AND id != ? LIMIT 1",
                (name, exclude_id),
            ).fetchone()
    return row is not None


def insert_prompt_set(
    name: str,
    prompt_type: str,
    content: str,
    translation: str = "",
    description: str = "",
    tags: str = "",
    composition_json: str = "{}",
    prompt_document_json: str = "{}",
) -> int:
    timestamp = now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO prompt_sets (
                name, type, content, translation, description, tags,
                composition_json, prompt_document_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                name,
                prompt_type,
                content,
                translation,
                description,
                tags,
                composition_json or "{}",
                prompt_document_json or "{}",
                timestamp,
                timestamp,
            ),
        )
        return int(cursor.lastrowid)


def update_prompt_set(
    prompt_id: int,
    name: str,
    prompt_type: str,
    content: str,
    translation: str = "",
    description: str = "",
    tags: str = "",
    composition_json: str = "{}",
    prompt_document_json: str = "{}",
) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE prompt_sets
            SET name = ?, type = ?, content = ?, translation = ?, description = ?, tags = ?,
                composition_json = ?, prompt_document_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                name,
                prompt_type,
                content,
                translation,
                description,
                tags,
                composition_json or "{}",
                prompt_document_json or "{}",
                now_iso(),
                prompt_id,
            ),
        )


def delete_prompt_set(prompt_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM prompt_sets WHERE id = ?", (prompt_id,))


def touch_prompt_set(prompt_id: int) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE prompt_sets SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
            (now_iso(), prompt_id),
        )


def update_prompt_sets_type(prompt_ids: list[int], prompt_type: str) -> int:
    """批量更新提示词集类型，返回更新条数。"""
    if not prompt_ids:
        return 0
    placeholders = ", ".join("?" for _ in prompt_ids)
    with get_connection() as conn:
        cursor = conn.execute(
            f"UPDATE prompt_sets SET type = ?, updated_at = ? WHERE id IN ({placeholders})",
            [prompt_type, now_iso(), *prompt_ids],
        )
        return int(cursor.rowcount)


def query_draw_images(
    date_from: str | None = None,
    date_to: str | None = None,
    model: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    batch_id: str | None = None,
    page: int = 1,
    page_size: int = config.QUERY_IMAGE_LIBRARY_PAGE_SIZE_DEFAULT,
) -> dict:
    """分页查询有图片的绘画记录。"""
    clauses = ["image_url IS NOT NULL"]
    params: list[str] = []
    if date_from:
        clauses.append("substr(started_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(started_at, 1, 10) <= ?")
        params.append(date_to)
    if model:
        clauses.append("model = ?")
        params.append(model)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if keyword:
        clauses.append("(prompt LIKE ? OR image_url LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    if batch_id:
        clauses.append("batch_id = ?")
        params.append(batch_id)
    where = f"WHERE {' AND '.join(clauses)}"
    with get_connection() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM draw_records {where}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM draw_records {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [dict(row) for row in rows],
    }


def list_draw_batches(
    date_from: str | None = None,
    date_to: str | None = None,
    model: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
) -> list[dict]:
    """图片库按批次分组统计。"""
    clauses = ["image_url IS NOT NULL"]
    params: list[str] = []
    if date_from:
        clauses.append("substr(started_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(started_at, 1, 10) <= ?")
        params.append(date_to)
    if model:
        clauses.append("model = ?")
        params.append(model)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if keyword:
        clauses.append("(prompt LIKE ? OR image_url LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    where = f"WHERE {' AND '.join(clauses)}"
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                batch_id,
                COUNT(*) AS count,
                SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count,
                SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS error_count,
                MAX(started_at) AS last_at,
                MAX(CASE WHEN image_url IS NOT NULL THEN image_url END) AS image_url
            FROM draw_records
            {where}
            GROUP BY batch_id
            ORDER BY last_at DESC
            """,
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def get_draw_image(record_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM draw_records WHERE id = ?", (record_id,)).fetchone()
    return dict(row) if row else None


def delete_draw_image(record_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM draw_records WHERE id = ?", (record_id,))


def cleanup_records_before(days: int) -> dict[str, int]:
    """清理指定天数之前的历史记录，仅删除数据库行，不删除图片文件。"""
    cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
    counts: dict[str, int] = {}
    with get_connection() as conn:
        for key, table, column in (
            ("agent", "agent_chat_records", "created_at"),
            ("draw", "draw_records", "started_at"),
            ("prompt", "prompt_agent_records", "started_at"),
        ):
            cursor = conn.execute(f"DELETE FROM {table} WHERE {column} < ?", (cutoff,))
            counts[key] = cursor.rowcount or 0
    return counts


def _draw_lora_names(row: sqlite3.Row) -> list[str]:
    names: list[str] = []
    try:
        raw = json.loads(row["loras_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        raw = []
    if isinstance(raw, list):
        for item in raw:
            name = str(item or "").strip()
            if not name:
                continue
            if name.endswith(".safetensors"):
                name = name[: -len(".safetensors")]
            if name not in names:
                names.append(name)
    if row["lora_anima_turbo"] and "anima-turbo-lora-v0.2" not in names:
        names.append("anima-turbo-lora-v0.2")
    if row["lora_high_contrast"] and "high-contrast aesthetic" not in names:
        names.append("high-contrast aesthetic")
    return names


def draw_stats(
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """聚合绘画记录：状态/模型/尺寸/LoRA 分布与每日趋势。"""
    clauses: list[str] = []
    params: list[str] = []
    if date_from:
        clauses.append("substr(started_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(started_at, 1, 10) <= ?")
        params.append(date_to)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT started_at, duration_seconds, model, width, height, status,
                   loras_json, lora_anima_turbo, lora_high_contrast
            FROM draw_records
            {where}
            """,
            params,
        ).fetchall()
    status_counts: dict[str, int] = {}
    model_counts: dict[str, int] = {}
    size_counts: dict[str, int] = {}
    lora_counts: dict[str, int] = {}
    combo_counts: dict[str, int] = {}
    daily: dict[str, dict] = {}
    duration_total = 0.0
    duration_count = 0
    for row in rows:
        status = row["status"] or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        model = row["model"] or "unknown"
        model_counts[model] = model_counts.get(model, 0) + 1
        size = f"{row['width'] or 0}x{row['height'] or 0}"
        size_counts[size] = size_counts.get(size, 0) + 1
        loras = _draw_lora_names(row)
        for name in loras:
            lora_counts[name] = lora_counts.get(name, 0) + 1
        if loras:
            combo = " + ".join(loras)
            combo_counts[combo] = combo_counts.get(combo, 0) + 1
        day = str(row["started_at"] or "")[:10]
        if day:
            entry = daily.setdefault(day, {"count": 0, "duration_total": 0.0, "duration_count": 0})
            entry["count"] += 1
            if row["duration_seconds"]:
                entry["duration_total"] += float(row["duration_seconds"])
                entry["duration_count"] += 1
                duration_total += float(row["duration_seconds"])
                duration_count += 1
    daily_list = [
        {
            "date": day,
            "count": value["count"],
            "avg_duration": round(value["duration_total"] / value["duration_count"], 2) if value["duration_count"] else 0,
        }
        for day, value in sorted(daily.items())
    ]
    return {
        "total": len(rows),
        "success_count": sum(1 for row in rows if str(row["status"] or "") == "success"),
        "error_count": sum(1 for row in rows if str(row["status"] or "") in {"error", "failed"}),
        "avg_duration": round(duration_total / duration_count, 1) if duration_count else 0,
        "status_counts": status_counts,
        "model_counts": model_counts,
        "size_counts": size_counts,
        "lora_counts": lora_counts,
        "combo_counts": combo_counts,
        "daily": daily_list[-30:],
    }


def save_batch_job(job: dict) -> None:
    """写入或更新批量绘画任务。"""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO batch_jobs (batch_id, status, total, done, current_group, results, error, created_at, finished_at, stop_requested, mode)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(batch_id) DO UPDATE SET
                status = excluded.status,
                total = excluded.total,
                done = excluded.done,
                current_group = excluded.current_group,
                results = excluded.results,
                error = excluded.error,
                finished_at = excluded.finished_at,
                stop_requested = excluded.stop_requested,
                mode = excluded.mode
            """,
            (
                job.get("batch_id"),
                job.get("status"),
                int(job.get("total") or 0),
                int(job.get("done") or 0),
                int(job.get("current_group") or 0),
                json.dumps(job.get("results") or [], ensure_ascii=False),
                job.get("error"),
                job.get("created_at"),
                job.get("finished_at"),
                1 if job.get("stop_requested") else 0,
                job.get("mode") or "generate",
            ),
        )


def get_batch_job(batch_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM batch_jobs WHERE batch_id = ?", (batch_id,)).fetchone()
    if not row:
        return None
    job = dict(row)
    job["results"] = json.loads(job["results"] or "[]")
    job["stop_requested"] = bool(job["stop_requested"])
    return job


def list_batch_jobs() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM batch_jobs ORDER BY created_at DESC").fetchall()
    jobs = []
    for row in rows:
        job = dict(row)
        job["results"] = json.loads(job["results"] or "[]")
        job["stop_requested"] = bool(job["stop_requested"])
        jobs.append(job)
    return jobs


def list_batch_jobs_raw() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM batch_jobs").fetchall()
    return [dict(row) for row in rows]


def list_prompt_sets_raw() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT name, type, use_count FROM prompt_sets").fetchall()
    return [dict(row) for row in rows]


def list_all_prompt_sets() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM prompt_sets ORDER BY id DESC").fetchall()
    return [dict(row) for row in rows]
