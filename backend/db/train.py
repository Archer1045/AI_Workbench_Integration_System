"""LoRA 使用统计、保护状态与训练任务。"""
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

# ---- lora protection / usage ----


def lora_usage_counts() -> dict[str, int]:
    """统计每个 LoRA 文件在绘画记录中的使用次数（含旧版标志位）。"""
    counts: dict[str, int] = {}
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT loras_json, lora_anima_turbo, lora_high_contrast FROM draw_records"
        ).fetchall()
    for row in rows:
        try:
            names = json.loads(row["loras_json"] or "[]")
        except json.JSONDecodeError:
            names = []
        for name in names:
            if isinstance(name, str) and name:
                key = name if name.endswith(".safetensors") else name + ".safetensors"
                counts[key] = counts.get(key, 0) + 1
        if row["lora_anima_turbo"]:
            counts["anima-turbo-lora-v0.2.safetensors"] = counts.get("anima-turbo-lora-v0.2.safetensors", 0) + 1
        if row["lora_high_contrast"]:
            counts["high-contrast aesthetic.safetensors"] = counts.get("high-contrast aesthetic.safetensors", 0) + 1
    return counts


def get_lora_protection(name: str) -> bool:
    with get_connection() as conn:
        row = conn.execute("SELECT 1 FROM lora_protections WHERE name = ?", (name,)).fetchone()
    return row is not None


def set_lora_protection(name: str, protected: bool) -> None:
    with get_connection() as conn:
        if protected:
            conn.execute(
                "INSERT INTO lora_protections (name, source, created_at) VALUES (?, 'loras', ?) ON CONFLICT(name) DO NOTHING",
                (name, now_iso()),
            )
        else:
            conn.execute("DELETE FROM lora_protections WHERE name = ?", (name,))


# ---- train job persistence ----


def save_train_job(job: dict) -> None:
    """持久化训练任务元数据（参数、状态、时间、Loss 摘要）。"""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO train_jobs (
                job_id, output_name, status, dit, resolution, repeats, batch_size,
                network_dim, network_alpha, learning_rate, epochs, save_every, max_steps,
                auto_convert, error, steps_done, steps_total, latest_loss, min_loss, best_step,
                created_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                output_name = excluded.output_name,
                status = excluded.status,
                dit = excluded.dit,
                resolution = excluded.resolution,
                repeats = excluded.repeats,
                batch_size = excluded.batch_size,
                network_dim = excluded.network_dim,
                network_alpha = excluded.network_alpha,
                learning_rate = excluded.learning_rate,
                epochs = excluded.epochs,
                save_every = excluded.save_every,
                max_steps = excluded.max_steps,
                auto_convert = excluded.auto_convert,
                error = excluded.error,
                steps_done = excluded.steps_done,
                steps_total = excluded.steps_total,
                latest_loss = excluded.latest_loss,
                min_loss = excluded.min_loss,
                best_step = excluded.best_step,
                created_at = excluded.created_at,
                finished_at = excluded.finished_at
            """,
            (
                job.get("job_id"),
                job.get("output_name"),
                job.get("status"),
                job.get("dit"),
                job.get("resolution"),
                job.get("repeats"),
                job.get("batch_size"),
                job.get("network_dim"),
                job.get("network_alpha"),
                job.get("learning_rate"),
                job.get("epochs"),
                job.get("save_every"),
                job.get("max_steps"),
                1 if job.get("auto_convert") else 0,
                job.get("error"),
                job.get("steps_done"),
                job.get("steps_total"),
                job.get("latest_loss"),
                job.get("min_loss"),
                job.get("best_step"),
                job.get("created_at"),
                job.get("finished_at"),
            ),
        )


def get_train_job(job_id: str) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM train_jobs WHERE job_id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_train_jobs(limit: int = 50) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM train_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]


def list_train_jobs_raw() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM train_jobs").fetchall()
    return [dict(row) for row in rows]
