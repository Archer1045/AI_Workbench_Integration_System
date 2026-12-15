"""数据库连接、迁移基础设施与共享常量。"""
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


DB_PATH = config.DB_PATH


class ResourceConflictError(RuntimeError):
    """Raised when a task cannot atomically acquire all requested resources."""

    def __init__(self, conflicts: list[dict]) -> None:
        self.conflicts = list(conflicts)
        super().__init__("task resource conflict")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_chat_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sender TEXT NOT NULL,
    content TEXT NOT NULL,
    retrieval_score REAL,
    source TEXT
);
CREATE TABLE IF NOT EXISTS draw_records (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      started_at TEXT NOT NULL,
      batch_id TEXT,
      group_index INTEGER,
      finished_at TEXT,
    duration_seconds REAL,
    prompt TEXT,
    prompt_translation TEXT,
    negative_prompt TEXT,
    negative_translation TEXT,
    prompt_document_json TEXT DEFAULT '{}',
    width INTEGER,
    height INTEGER,
    steps INTEGER,
    cfg REAL,
    loras_json TEXT DEFAULT '[]',
    model TEXT,
    lora_anima_turbo INTEGER DEFAULT 0,
    lora_high_contrast INTEGER DEFAULT 0,
    image_path TEXT,
    image_url TEXT,
    seed INTEGER,
    status TEXT,
    error TEXT,
    edit_mode TEXT DEFAULT 'generate',
    source_record_id INTEGER,
    source_image_path TEXT,
    mask_image_path TEXT,
    masked_prompt TEXT,
    inpaint_denoise REAL,
    edit_params_json TEXT DEFAULT '{}',
    review_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS prompt_agent_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_seconds REAL,
    mode TEXT,
    user_input TEXT,
    image_path TEXT,
    description TEXT,
    prompt_result TEXT,
    model TEXT,
    status TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS prompt_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT '其他',
    content TEXT NOT NULL,
    translation TEXT DEFAULT '',
    description TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    composition_json TEXT DEFAULT '{}',
    prompt_document_json TEXT DEFAULT '{}',
    use_count INTEGER DEFAULT 0,
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_jobs (
    batch_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    total INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    current_group INTEGER DEFAULT 0,
    results TEXT DEFAULT '[]',
    error TEXT,
    created_at TEXT,
    finished_at TEXT,
    stop_requested INTEGER DEFAULT 0,
    mode TEXT DEFAULT 'generate'
);
CREATE TABLE IF NOT EXISTS companion_personas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    source TEXT DEFAULT '',
    relationship TEXT DEFAULT '恋人',
    gender TEXT DEFAULT '',
    personality TEXT DEFAULT '',
    tone TEXT DEFAULT '',
    appearance TEXT DEFAULT '',
    catchphrases TEXT DEFAULT '',
    avatar TEXT DEFAULT '',
    config_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    persona_id INTEGER NOT NULL,
    title TEXT DEFAULT '新会话',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    persona_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    emotion TEXT DEFAULT '',
    image_path TEXT DEFAULT '',
    image_description TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    persona_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding TEXT DEFAULT '',
    importance INTEGER DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS companion_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS lora_protections (
    name TEXT PRIMARY KEY,
    source TEXT DEFAULT 'loras',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS train_jobs (
    job_id TEXT PRIMARY KEY,
    output_name TEXT,
    status TEXT,
    dit TEXT,
    resolution INTEGER,
    repeats INTEGER,
    batch_size INTEGER,
    network_dim INTEGER,
    network_alpha INTEGER,
    learning_rate REAL,
    epochs INTEGER,
    save_every INTEGER,
    max_steps INTEGER,
    auto_convert INTEGER DEFAULT 0,
    error TEXT,
    steps_done INTEGER,
    steps_total INTEGER,
    latest_loss REAL,
    min_loss REAL,
    best_step INTEGER,
    created_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS video_scripts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_input TEXT NOT NULL,
    script_json TEXT NOT NULL DEFAULT '{}',
    model TEXT DEFAULT '',
    content_limited INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS video_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    script_id INTEGER,
    keyframe_name TEXT,
    video_name TEXT,
    prompt TEXT DEFAULT '',
    negative_prompt TEXT DEFAULT '',
    model TEXT DEFAULT '',
    loras TEXT DEFAULT '[]',
    seed INTEGER,
    width INTEGER,
    height INTEGER,
    frames INTEGER,
    fps INTEGER DEFAULT 24,
    status TEXT DEFAULT 'running',
    error TEXT,
    duration_seconds REAL,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS character_appearance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character_name TEXT NOT NULL COLLATE NOCASE,
    work TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    appearance_tags TEXT NOT NULL DEFAULT '',
    clothing_tags TEXT NOT NULL DEFAULT '',
    full_prompt TEXT NOT NULL DEFAULT '',
    confidence REAL DEFAULT 0,
    source TEXT DEFAULT 'llm',
    note TEXT DEFAULT '',
    corrected INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(character_name, work)
);
CREATE TABLE IF NOT EXISTS character_appearance_presets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preset_id TEXT NOT NULL,
    name TEXT NOT NULL,
    work TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '自由备注',
    identity_tags TEXT NOT NULL DEFAULT '[]',
    appearance_tags TEXT NOT NULL DEFAULT '[]',
    clothing_tags TEXT NOT NULL DEFAULT '[]',
            expression_tags TEXT NOT NULL DEFAULT '[]',
            outfit_id TEXT NOT NULL DEFAULT '',
            outfit_set_id TEXT NOT NULL DEFAULT '',
            outfit_set_version INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'user',
    version INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(preset_id, version)
);
CREATE INDEX IF NOT EXISTS idx_agent_created ON agent_chat_records(created_at);
CREATE INDEX IF NOT EXISTS idx_draw_started ON draw_records(started_at);
CREATE INDEX IF NOT EXISTS idx_prompt_started ON prompt_agent_records(started_at);
CREATE INDEX IF NOT EXISTS idx_prompt_sets_created ON prompt_sets(created_at);
CREATE INDEX IF NOT EXISTS idx_companion_sessions_persona ON companion_sessions(persona_id);
CREATE INDEX IF NOT EXISTS idx_companion_messages_session ON companion_messages(session_id);
CREATE INDEX IF NOT EXISTS idx_companion_memories_persona ON companion_memories(persona_id);
CREATE INDEX IF NOT EXISTS idx_character_appearance_presets_lookup
    ON character_appearance_presets(preset_id, version);
CREATE INDEX IF NOT EXISTS idx_character_appearance_presets_filter
    ON character_appearance_presets(category, source, enabled);
CREATE TABLE IF NOT EXISTS outfit_presets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preset_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '用户套装',
    gender_scope TEXT NOT NULL DEFAULT '女',
    character_scope_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'user',
    version INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    rating TEXT NOT NULL DEFAULT '普通',
    content_hash TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(preset_id, version)
);
CREATE TABLE IF NOT EXISTS outfit_preset_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    outfit_preset_id INTEGER NOT NULL,
    clothing_id TEXT NOT NULL,
    slot TEXT NOT NULL,
    colors_json TEXT NOT NULL DEFAULT '{}',
    layer_state TEXT NOT NULL DEFAULT '完整',
    layer_order INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    covers_json TEXT NOT NULL DEFAULT '[]',
    clothing_version INTEGER NOT NULL DEFAULT 1,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(outfit_preset_id, layer_order)
);
CREATE INDEX IF NOT EXISTS idx_outfit_presets_lookup
    ON outfit_presets(preset_id, version);
CREATE INDEX IF NOT EXISTS idx_outfit_presets_filter
    ON outfit_presets(category, source, enabled);
CREATE INDEX IF NOT EXISTS idx_outfit_preset_items_outfit
    ON outfit_preset_items(outfit_preset_id, layer_order);
"""


_TABLES = {
    "agent": "agent_chat_records",
    "draw": "draw_records",
    "prompt": "prompt_agent_records",
    "video": "video_records",
}


# SQLite 版本化迁移：新库与旧库都从 user_version=0 开始依次执行。
SCHEMA_VERSION = 39


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def backup_database(dest_dir) -> dict:
    """用 SQLite 在线备份机制复制当前数据库，返回备份信息。"""
    from pathlib import Path

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    backup_path = dest / f"rider_studio_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    source = sqlite3.connect(str(DB_PATH))
    target = sqlite3.connect(str(backup_path))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    return {
        "path": str(backup_path),
        "size_mb": round(backup_path.stat().st_size / (1024 * 1024), 2),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
