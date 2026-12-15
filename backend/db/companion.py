"""情感陪伴人设、会话、记忆与设置。"""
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

# ---- companion module ----


def list_companion_personas() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM companion_personas ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def get_companion_persona(persona_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM companion_personas WHERE id = ?", (persona_id,)).fetchone()
    return dict(row) if row else None


def insert_companion_persona(data: dict) -> int:
    timestamp = now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO companion_personas (name, source, relationship, gender, personality, tone, appearance, catchphrases, avatar, config_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data.get("name", ""),
                data.get("source", ""),
                data.get("relationship", "恋人"),
                data.get("gender", ""),
                data.get("personality", ""),
                data.get("tone", ""),
                data.get("appearance", ""),
                data.get("catchphrases", ""),
                data.get("avatar", ""),
                json.dumps(data.get("config_json") or {}, ensure_ascii=False),
                timestamp,
                timestamp,
            ),
        )
        return int(cursor.lastrowid)


def update_companion_persona(persona_id: int, data: dict) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            UPDATE companion_personas
            SET name = ?, source = ?, relationship = ?, gender = ?, personality = ?, tone = ?, appearance = ?, catchphrases = ?, avatar = ?, config_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                data.get("name", ""),
                data.get("source", ""),
                data.get("relationship", "恋人"),
                data.get("gender", ""),
                data.get("personality", ""),
                data.get("tone", ""),
                data.get("appearance", ""),
                data.get("catchphrases", ""),
                data.get("avatar", ""),
                json.dumps(data.get("config_json") or {}, ensure_ascii=False),
                now_iso(),
                persona_id,
            ),
        )


def update_companion_persona_appearance(persona_id: int, appearance: str) -> None:
    """仅回填外观特征，不覆盖用户其他字段。"""
    with get_connection() as conn:
        conn.execute(
            "UPDATE companion_personas SET appearance = ?, updated_at = ? WHERE id = ?",
            (appearance, now_iso(), persona_id),
        )


def delete_companion_persona(persona_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM companion_personas WHERE id = ?", (persona_id,))
        conn.execute("DELETE FROM companion_sessions WHERE persona_id = ?", (persona_id,))
        conn.execute("DELETE FROM companion_messages WHERE persona_id = ?", (persona_id,))
        conn.execute("DELETE FROM companion_memories WHERE persona_id = ?", (persona_id,))


def list_companion_sessions(persona_id: int) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM companion_sessions WHERE persona_id = ? ORDER BY updated_at DESC",
            (persona_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_companion_session(session_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM companion_sessions WHERE id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def create_companion_session(persona_id: int, title: str = "新会话") -> int:
    timestamp = now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO companion_sessions (persona_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (persona_id, title, timestamp, timestamp),
        )
        return int(cursor.lastrowid)


def delete_companion_session(session_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM companion_messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM companion_sessions WHERE id = ?", (session_id,))


def list_companion_messages(session_id: int, limit: int = 50) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM companion_messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def insert_companion_message(
    session_id: int,
    persona_id: int,
    role: str,
    content: str,
    emotion: str = "",
    image_path: str = "",
    image_description: str = "",
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO companion_messages (session_id, persona_id, role, content, emotion, image_path, image_description, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, persona_id, role, content, emotion, image_path, image_description, now_iso()),
        )
        return int(cursor.lastrowid)


def list_companion_memories(persona_id: int) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM companion_memories WHERE persona_id = ? ORDER BY id DESC",
            (persona_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def insert_companion_memory(persona_id: int, content: str, embedding: str = "", importance: int = 1) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO companion_memories (persona_id, content, embedding, importance, created_at) VALUES (?, ?, ?, ?, ?)",
            (persona_id, content, embedding, importance, now_iso()),
        )
        return int(cursor.lastrowid)


def delete_companion_memory(memory_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM companion_memories WHERE id = ?", (memory_id,))


def get_companion_setting(key: str, default: str = "") -> str:
    with get_connection() as conn:
        row = conn.execute("SELECT value FROM companion_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_companion_setting(key: str, value: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO companion_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def companion_summary() -> dict:
    """情感陪伴汇总：会话数、活跃会话、消息数、记忆数、按人设消息数与最近情绪。"""
    with get_connection() as conn:
        sessions = conn.execute("SELECT COUNT(*) FROM companion_sessions").fetchone()[0]
        active_cutoff = (datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)).isoformat(
            timespec="seconds"
        )
        active_sessions = conn.execute(
            "SELECT COUNT(*) FROM companion_sessions WHERE updated_at >= ?",
            (active_cutoff,),
        ).fetchone()[0]
        messages = conn.execute("SELECT COUNT(*) FROM companion_messages").fetchone()[0]
        memories = conn.execute("SELECT COUNT(*) FROM companion_memories").fetchone()[0]
        rows = conn.execute(
            "SELECT persona_id, COUNT(*) AS count FROM companion_messages GROUP BY persona_id"
        ).fetchall()
        personas = conn.execute("SELECT id, name FROM companion_personas").fetchall()
        emotion_rows = conn.execute(
            "SELECT emotion FROM companion_messages WHERE emotion != '' ORDER BY id DESC LIMIT 100"
        ).fetchall()
    names = {row["id"]: row["name"] for row in personas}
    by_persona = {names.get(row["persona_id"], f"人设 {row['persona_id']}"): row["count"] for row in rows}
    recent_emotions: dict[str, int] = {}
    for row in emotion_rows:
        emotion = str(row["emotion"] or "平静")
        recent_emotions[emotion] = recent_emotions.get(emotion, 0) + 1
    return {
        "sessions": sessions,
        "active_sessions": active_sessions,
        "messages": messages,
        "memories": memories,
        "by_persona": by_persona,
        "recent_emotions": recent_emotions,
    }
