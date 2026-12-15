"""视频脚本与视频记录。"""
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

# ---- AI video module ----


def insert_video_script(
    source_input: str,
    script: dict,
    model: str,
    content_limited: bool,
) -> int:
    """保存 AI 视频单镜头剧本；script 以 JSON 落库。"""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO video_scripts (source_input, script_json, model, content_limited, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                source_input,
                json.dumps(script, ensure_ascii=False),
                model,
                1 if content_limited else 0,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def get_video_script(script_id: int) -> dict | None:
    """按 id 读取剧本并解析 script_json。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM video_scripts WHERE id = ?", (script_id,)
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    try:
        item["script"] = json.loads(item.pop("script_json") or "{}")
    except json.JSONDecodeError:
        item["script"] = {}
    item["content_limited"] = bool(item["content_limited"])
    return item


def list_video_scripts(limit: int = 50) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM video_scripts ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    items: list[dict] = []
    for row in rows:
        item = dict(row)
        try:
            item["script"] = json.loads(item.pop("script_json") or "{}")
        except json.JSONDecodeError:
            item["script"] = {}
        item["content_limited"] = bool(item["content_limited"])
        items.append(item)
    return items


def insert_video_record(
    job_id: str,
    script_id: int | None,
    keyframe_name: str,
    prompt: str,
    negative_prompt: str,
    model: str,
    loras: list[str],
    seed: int,
    width: int,
    height: int,
    frames: int,
    fps: int,
    status: str = "running",
) -> int:
    """创建成片记录；视频完成前 video_name 为空。"""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO video_records (
                job_id, script_id, keyframe_name, video_name, prompt, negative_prompt,
                model, loras, seed, width, height, frames, fps, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                script_id,
                keyframe_name,
                None,
                prompt,
                negative_prompt,
                model,
                json.dumps(loras, ensure_ascii=False),
                seed,
                width,
                height,
                frames,
                fps,
                status,
                now_iso(),
            ),
        )
        return int(cursor.lastrowid)


def _video_record_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    try:
        item["loras"] = json.loads(item.get("loras") or "[]")
    except json.JSONDecodeError:
        item["loras"] = []
    return item


def get_video_record_by_job(job_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM video_records WHERE job_id = ?", (job_id,)
        ).fetchone()
    return _video_record_row(row) if row else None


def get_video_record(record_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM video_records WHERE id = ?", (record_id,)
        ).fetchone()
    return _video_record_row(row) if row else None


def update_video_record_result(
    job_id: str,
    status: str,
    error: str | None = None,
    video_name: str | None = None,
    duration_seconds: float | None = None,
) -> dict | None:
    """更新成片记录终态；由任务 job_id 定位。"""
    finished_at = None if status == "running" else now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE video_records
            SET status = ?, error = ?, video_name = ?, duration_seconds = ?, finished_at = ?
            WHERE job_id = ?
            """,
            (status, error, video_name, duration_seconds, finished_at, job_id),
        )
    return get_video_record_by_job(job_id)


def list_video_records(limit: int = 100) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM video_records ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_video_record_row(row) for row in rows]


def list_video_records_raw() -> list[dict]:
    """数据看板原始统计用，不解析 loras。"""
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM video_records").fetchall()
    return [dict(row) for row in rows]


def delete_video_record(record_id: int) -> dict | None:
    """删除成片记录并返回删除前的元数据，供文件清理使用。"""
    record = get_video_record(record_id)
    if not record:
        return None
    with get_connection() as conn:
        conn.execute("DELETE FROM video_records WHERE id = ?", (record_id,))
    return record


def mark_interrupted_video_records() -> int:
    """后端重启后，把仍在 running 的成片记录标记为 interrupted。"""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            UPDATE video_records
            SET status = 'interrupted', error = '后端重启中断，任务无法继续', finished_at = ?
            WHERE status = 'running'
            """,
            (now_iso(),),
        )
        return int(cursor.rowcount)
