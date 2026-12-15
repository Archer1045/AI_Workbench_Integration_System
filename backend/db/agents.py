"""Agent 会话与消息存储。"""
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

def insert_agent_message(
    session_id: str,
    sender: str,
    content: str,
    retrieval_score: float | None = None,
    source: str | None = None,
) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO agent_chat_records (session_id, created_at, sender, content, retrieval_score, source) VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, now_iso(), sender, content, retrieval_score, source),
        )
        return int(cursor.lastrowid)


def list_agent_sessions(limit: int = 100) -> list[dict]:
    """招聘 Agent 会话列表：最近消息时间、最后提问、消息数。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                t.session_id,
                MAX(t.created_at) AS last_at,
                COUNT(*) AS message_count,
                (
                    SELECT content FROM agent_chat_records t2
                    WHERE t2.session_id = t.session_id AND t2.sender = 'user'
                    ORDER BY t2.id DESC LIMIT 1
                ) AS last_message
            FROM agent_chat_records t
            GROUP BY t.session_id
            ORDER BY last_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_agent_messages(session_id: str, limit: int = 100) -> list[dict]:
    """按时间正序返回招聘 Agent 会话消息。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, sender, content, source, retrieval_score, created_at
            FROM agent_chat_records
            WHERE session_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def delete_agent_session(session_id: str) -> None:
    """删除招聘 Agent 会话全部消息。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM agent_chat_records WHERE session_id = ?", (session_id,))
