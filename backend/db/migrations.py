"""数据库迁移 001-039、种子数据与初始化入口。"""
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
    SCHEMA_VERSION, _SCHEMA, _table_columns, get_connection, now_iso,
)
from .characters import (
    _decode_json_tags, _insert_outfit_row, _split_identity_tags,
)

def _migration_001_compat(conn: sqlite3.Connection) -> None:
    """迁移 1：旧库补齐此前以散装 ensure 方式添加的列（幂等）。"""
    draw_columns = _table_columns(conn, "draw_records")
    if "loras_json" not in draw_columns:
        conn.execute("ALTER TABLE draw_records ADD COLUMN loras_json TEXT DEFAULT '[]'")
    if "model" not in draw_columns:
        conn.execute("ALTER TABLE draw_records ADD COLUMN model TEXT")
    if "batch_id" not in draw_columns:
        conn.execute("ALTER TABLE draw_records ADD COLUMN batch_id TEXT")
    if "group_index" not in draw_columns:
        conn.execute("ALTER TABLE draw_records ADD COLUMN group_index INTEGER")

    persona_columns = _table_columns(conn, "companion_personas")
    if "gender" not in persona_columns:
        conn.execute("ALTER TABLE companion_personas ADD COLUMN gender TEXT DEFAULT ''")
    if "appearance" not in persona_columns:
        conn.execute("ALTER TABLE companion_personas ADD COLUMN appearance TEXT DEFAULT ''")

    message_columns = _table_columns(conn, "companion_messages")
    if "image_path" not in message_columns:
        conn.execute("ALTER TABLE companion_messages ADD COLUMN image_path TEXT DEFAULT ''")
    if "image_description" not in message_columns:
        conn.execute("ALTER TABLE companion_messages ADD COLUMN image_description TEXT DEFAULT ''")


def _migration_002_background_jobs(conn: sqlite3.Connection) -> None:
    """迁移 2：统一任务注册表持久化表。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS background_jobs (
            job_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            total INTEGER DEFAULT 0,
            done INTEGER DEFAULT 0,
            current TEXT DEFAULT '',
            error TEXT,
            stop_requested INTEGER DEFAULT 0,
            payload TEXT DEFAULT '{}',
            created_at TEXT,
            updated_at TEXT,
            finished_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_kind_status ON background_jobs(kind, status)"
    )


def _migration_003_video(conn: sqlite3.Connection) -> None:
    """迁移 3：AI 视频剧本与成片业务表（任务状态仍走 background_jobs）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS video_scripts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_input TEXT NOT NULL,
            script_json TEXT NOT NULL DEFAULT '{}',
            model TEXT DEFAULT '',
            content_limited INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_video_records_job ON video_records(job_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_video_records_created ON video_records(created_at)")


def _migration_004_prompt_set_composition(conn: sqlite3.Connection) -> None:
    """迁移 4：提示词集保存可重算的预设组合元数据。"""
    columns = _table_columns(conn, "prompt_sets")
    if "composition_json" not in columns:
        conn.execute("ALTER TABLE prompt_sets ADD COLUMN composition_json TEXT DEFAULT '{}'")


def _migration_005_preset_asset_workshop(conn: sqlite3.Connection) -> None:
    """迁移 5：预设缩略图源图、候选、正式版本和批量任务明细。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            preset_type TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            source_kind TEXT NOT NULL,
            managed_path TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_sources_lookup "
        "ON preset_asset_sources(preset_type, preset_id, active, revision)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT,
            preset_type TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            source_revision_id INTEGER,
            generation_mode TEXT NOT NULL,
            status TEXT NOT NULL,
            original_path TEXT,
            preview_path TEXT,
            thumbnail_path TEXT,
            params_json TEXT NOT NULL DEFAULT '{}',
            prompt_positive TEXT NOT NULL DEFAULT '',
            prompt_negative TEXT NOT NULL DEFAULT '',
            template_version TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            loras_json TEXT NOT NULL DEFAULT '[]',
            seed INTEGER,
            generation_width INTEGER NOT NULL DEFAULT 0,
            generation_height INTEGER NOT NULL DEFAULT 0,
            output_width INTEGER NOT NULL DEFAULT 0,
            output_height INTEGER NOT NULL DEFAULT 0,
            crop_json TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_candidates_lookup "
        "ON preset_asset_candidates(preset_type, preset_id, status, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_candidates_job "
        "ON preset_asset_candidates(job_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            preset_type TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            candidate_id INTEGER,
            public_path TEXT NOT NULL,
            dist_path TEXT NOT NULL,
            mime_type TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            sha256 TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(preset_type, preset_id, version)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_versions_lookup "
        "ON preset_asset_versions(preset_type, preset_id, active, version)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_job_items (
            job_id TEXT NOT NULL,
            item_index INTEGER NOT NULL,
            preset_type TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            candidate_id INTEGER,
            status TEXT NOT NULL,
            params_json TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(job_id, item_index)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_job_items_status "
        "ON preset_asset_job_items(job_id, status)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event TEXT NOT NULL,
            preset_type TEXT NOT NULL DEFAULT '',
            preset_id TEXT NOT NULL DEFAULT '',
            candidate_id INTEGER,
            job_id TEXT,
            detail_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_audit_lookup "
        "ON preset_asset_audit(preset_type, preset_id, id)"
    )


def _migration_006_prompt_document(conn: sqlite3.Connection) -> None:
    """迁移 6：结构化提示词快照和本地角色外观预设。"""
    if "prompt_document_json" not in _table_columns(conn, "prompt_sets"):
        conn.execute(
            "ALTER TABLE prompt_sets ADD COLUMN prompt_document_json TEXT DEFAULT '{}'"
        )
    if "prompt_document_json" not in _table_columns(conn, "draw_records"):
        conn.execute(
            "ALTER TABLE draw_records ADD COLUMN prompt_document_json TEXT DEFAULT '{}'"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_appearance_presets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            preset_id TEXT NOT NULL,
            name TEXT NOT NULL,
            work TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '自由备注',
            appearance_tags TEXT NOT NULL DEFAULT '[]',
            clothing_tags TEXT NOT NULL DEFAULT '[]',
    expression_tags TEXT NOT NULL DEFAULT '[]',
    outfit_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'user',
            version INTEGER NOT NULL DEFAULT 1,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(preset_id, version)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_character_appearance_presets_lookup "
        "ON character_appearance_presets(preset_id, version)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_character_appearance_presets_filter "
        "ON character_appearance_presets(category, source, enabled)"
    )
    _seed_builtin_appearance_presets(conn)


def _seed_builtin_appearance_presets(conn: sqlite3.Connection) -> None:
    """写入不指向具体作品角色的通用外观模板。"""
    builtins = (
        (
            "builtin_soft_anime_girl",
            "柔和动漫少女",
            "",
            "脸部",
            ["soft youthful face", "delicate features"],
            ["simple pastel outfit"],
            ["gentle smile"],
        ),
        (
            "builtin_elegant_adult_woman",
            "优雅成熟女性",
            "",
            "体型",
            ["elegant adult woman", "slender mature figure"],
            ["tailored dress"],
            ["calm confident expression"],
        ),
        (
            "builtin_youthful_boy",
            "清爽少年",
            "",
            "脸部",
            ["youthful boyish face", "clear eyes"],
            ["casual shirt"],
            ["bright neutral expression"],
        ),
        (
            "builtin_masculine_man",
            "沉稳成年男性",
            "",
            "体型",
            ["masculine adult man", "broad shoulders"],
            ["dark fitted jacket"],
            ["steady expression"],
        ),
        (
            "builtin_androgynous",
            "中性气质",
            "",
            "脸部",
            ["androgynous beauty", "balanced facial features"],
            ["minimal monochrome outfit"],
            ["ambiguous calm expression"],
        ),
        (
            "builtin_fantasy_humanoid",
            "幻想系人形",
            "",
            "身体特征与配饰",
            ["fantasy humanoid features", "subtle nonhuman traits"],
            ["layered fantasy clothing"],
            ["mysterious expression"],
        ),
    )
    now = now_iso()
    for preset_id, name, work, category, appearance, clothing, expression in builtins:
        conn.execute(
            """
            INSERT OR IGNORE INTO character_appearance_presets (
                preset_id, name, work, category, appearance_tags, clothing_tags,
                expression_tags, note, source, version, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'builtin', 1, 1, ?, ?)
            """,
            (
                preset_id,
                name,
                work,
                category,
                json.dumps(appearance, ensure_ascii=False),
                json.dumps(clothing, ensure_ascii=False),
                json.dumps(expression, ensure_ascii=False),
                "本地通用模板，不包含具体作品角色设定。",
                now,
                now,
            ),
        )


def _migration_007_builtin_character_presets(conn: sqlite3.Connection) -> None:
    """迁移 7：写入作品角色的身份与固有外貌预设。"""
    _seed_builtin_character_presets(conn)


def _migration_008_character_preset_expansion(conn: sqlite3.Connection) -> None:
    """迁移 8：补充鸣潮、绝区零与崩坏3角色预设。"""
    _seed_builtin_character_presets(conn)


def _migration_009_girls_frontline_2_character_expansion(conn: sqlite3.Connection) -> None:
    """迁移 9：录入《少女前线2》角色并修正月下誓约显示名。"""
    _seed_builtin_character_presets(conn)
    conn.execute(
        """
        UPDATE character_appearance_presets
        SET name = ?, updated_at = ?
        WHERE preset_id = ?
        """,
        (
            "月下誓约-予爱以心",
            now_iso(),
            "builtin_character_honkai_impact_3rd_big_luna",
        ),
    )


def _migration_010_character_preset_expansion(conn: sqlite3.Connection) -> None:
    """迁移 10：补充用户确认的 51 名作品角色与默认服装。"""
    _seed_builtin_character_presets(conn)


def _migration_011_preset_asset_queue_recovery(conn: sqlite3.Connection) -> None:
    """迁移 11：预设任务提交幂等、恢复元数据与重试状态。"""
    item_columns = _table_columns(conn, "preset_asset_job_items")
    if "attempt_count" not in item_columns:
        conn.execute(
            "ALTER TABLE preset_asset_job_items "
            "ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0"
        )
    if "next_retry_at" not in item_columns:
        conn.execute(
            "ALTER TABLE preset_asset_job_items ADD COLUMN next_retry_at TEXT"
        )
    if "retry_backoff_seconds" not in item_columns:
        conn.execute(
            "ALTER TABLE preset_asset_job_items "
            "ADD COLUMN retry_backoff_seconds INTEGER NOT NULL DEFAULT 0"
        )
    if "last_error_code" not in item_columns:
        conn.execute(
            "ALTER TABLE preset_asset_job_items ADD COLUMN last_error_code TEXT"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_job_requests (
            job_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            request_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_job_requests_created "
        "ON preset_asset_job_requests(created_at)"
    )


def _migration_012_preset_asset_write_leases(conn: sqlite3.Connection) -> None:
    """迁移 12：为正式素材采纳与回滚提供跨进程唯一写入租约。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS preset_asset_write_leases (
            preset_type TEXT NOT NULL,
            preset_id TEXT NOT NULL,
            operation TEXT NOT NULL,
            candidate_id INTEGER,
            target_version_id INTEGER,
            expected_revision INTEGER NOT NULL,
            owner_token TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            expires_at REAL NOT NULL,
            PRIMARY KEY (preset_type, preset_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_preset_asset_write_leases_expiry "
        "ON preset_asset_write_leases(expires_at)"
    )


def _migration_013_task_resources_and_activity(conn: sqlite3.Connection) -> None:
    """迁移 13：通用任务资源租约与活动审计事件。"""
    columns = _table_columns(conn, "background_jobs")
    if "resources_json" not in columns:
        conn.execute(
            "ALTER TABLE background_jobs ADD COLUMN resources_json TEXT NOT NULL DEFAULT '[]'"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_resource_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resource_key TEXT NOT NULL,
            job_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            mode TEXT NOT NULL,
            owner_token TEXT NOT NULL,
            acquired_at TEXT NOT NULL,
            heartbeat_at TEXT NOT NULL,
            expires_at REAL NOT NULL,
            released_at TEXT,
            release_reason TEXT
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_task_resource_claims_active_job "
        "ON task_resource_claims(job_id, resource_key) WHERE released_at IS NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_resource_claims_active_resource "
        "ON task_resource_claims(resource_key, expires_at) WHERE released_at IS NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_resource_claims_expiry "
        "ON task_resource_claims(expires_at)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS activity_events (
            event_id TEXT PRIMARY KEY,
            occurred_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            module TEXT NOT NULL DEFAULT '',
            actor_type TEXT NOT NULL DEFAULT 'system',
            job_id TEXT,
            kind TEXT,
            severity TEXT NOT NULL DEFAULT 'info',
            summary TEXT NOT NULL DEFAULT '',
            correlation_id TEXT,
            payload TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_activity_events_occurred "
        "ON activity_events(occurred_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_activity_events_job "
        "ON activity_events(job_id, occurred_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_activity_events_type "
        "ON activity_events(event_type, occurred_at DESC)"
    )


def _seed_builtin_character_presets(conn: sqlite3.Connection) -> None:
    """默认服装独立维护在服装预设目录中。"""
    if "outfit_id" not in _table_columns(conn, "character_appearance_presets"):
        conn.execute(
            "ALTER TABLE character_appearance_presets "
            "ADD COLUMN outfit_id TEXT NOT NULL DEFAULT ''"
        )
    now = now_iso()
    for item in character_presets.BUILTIN_CHARACTER_PRESETS:
        conn.execute(
            """
            INSERT OR IGNORE INTO character_appearance_presets (
                preset_id, name, work, category, appearance_tags, clothing_tags,
                expression_tags, outfit_id, note, source, version, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, '角色', ?, '[]', '[]', ?, ?, 'builtin', 1, 1, ?, ?)
            """,
            (
                item["preset_id"],
                item["name"],
                item["work"],
                json.dumps(item["appearance_tags"], ensure_ascii=False),
                item["outfit_id"],
                "作品角色身份与固有外貌；默认服装见角色服装预设。",
                now,
                now,
            ),
        )


def _migration_014_character_prompt_batches(conn: sqlite3.Connection) -> None:
    """Seed batches 01-02 and version-upgrade revised built-in presets."""
    _seed_builtin_character_presets(conn)
    now = now_iso()
    for preset_id in character_prompt_presets.REVISED_PRESET_IDS:
        item = character_prompt_presets.CHARACTER_PROMPT_PRESETS_BY_ID[preset_id]
        current = conn.execute(
            """
            SELECT version, name, work, appearance_tags
            FROM character_appearance_presets
            WHERE preset_id = ?
            ORDER BY version DESC LIMIT 1
            """,
            (preset_id,),
        ).fetchone()
        if not current:
            continue
        appearance_tags = json.dumps(item["appearance_tags"], ensure_ascii=False)
        if (
            current["name"] == item["name"]
            and current["work"] == item["work"]
            and current["appearance_tags"] == appearance_tags
        ):
            continue
        conn.execute(
            """
            INSERT INTO character_appearance_presets (
                preset_id, name, work, category, appearance_tags, clothing_tags,
                expression_tags, outfit_id, note, source, version, enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, '[]', '[]', ?, ?, 'builtin', ?, 1, ?, ?)
            """,
            (
                preset_id,
                item["name"],
                item["work"],
                item["category"],
                appearance_tags,
                item["outfit_id"],
                "Character prompt batch 01-02 confirmed revision; default outfit is stored separately.",
                int(current["version"]) + 1,
                now,
                now,
            ),
        )


def _migration_015_character_prompt_batch_03(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Azur Lane character prompt batch 03."""
    _seed_builtin_character_presets(conn)


def _migration_016_character_prompt_batch_04(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Azur Lane character prompt batch 04."""
    _seed_builtin_character_presets(conn)


def _migration_017_character_prompt_batch_05(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Azur Lane character prompt batch 05."""
    _seed_builtin_character_presets(conn)


def _migration_018_character_prompt_batch_06(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Azur Lane character prompt batch 06."""
    _seed_builtin_character_presets(conn)


def _migration_019_character_prompt_batch_07(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Azur Lane and Arknights character prompt batch 07."""
    _seed_builtin_character_presets(conn)


def _migration_020_character_prompt_batch_08(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Arknights and Wuthering Waves character prompt batch 08."""
    _seed_builtin_character_presets(conn)


def _migration_021_character_prompt_batch_09(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Wuthering Waves character prompt batch 09."""
    _seed_builtin_character_presets(conn)


def _migration_022_inpaint(conn: sqlite3.Connection) -> None:
    """Add local-inpaint lineage fields and batch job mode."""
    draw_columns = _table_columns(conn, "draw_records")
    additions = {
        "edit_mode": "TEXT DEFAULT 'generate'",
        "source_record_id": "INTEGER",
        "source_image_path": "TEXT",
        "mask_image_path": "TEXT",
        "masked_prompt": "TEXT",
        "inpaint_denoise": "REAL",
        "edit_params_json": "TEXT DEFAULT '{}'",
    }
    for name, definition in additions.items():
        if name not in draw_columns:
            conn.execute(f"ALTER TABLE draw_records ADD COLUMN {name} {definition}")

    batch_columns = _table_columns(conn, "batch_jobs")
    if "mode" not in batch_columns:
        conn.execute("ALTER TABLE batch_jobs ADD COLUMN mode TEXT DEFAULT 'generate'")


def _migration_023_fgo_character_presets(conn: sqlite3.Connection) -> None:
    """Seed the confirmed FGO character appearances and breakthrough forms."""
    _seed_builtin_character_presets(conn)


def _migration_024_lady_avalon_first_ascension(conn: sqlite3.Connection) -> None:
    """Replace Lady Avalon's final-ascension preset with the confirmed A1 form."""
    conn.execute(
        """
        DELETE FROM character_appearance_presets
        WHERE preset_id = 'builtin_character_fgo_2800300_pretender_a4'
          AND source = 'builtin'
        """
    )
    _seed_builtin_character_presets(conn)


def _migration_025_lady_avalon_second_ascension(conn: sqlite3.Connection) -> None:
    """Add Lady Avalon's second-ascension preset alongside A1."""
    _seed_builtin_character_presets(conn)


def _migration_026_kiyohime_third_ascension(conn: sqlite3.Connection) -> None:
    """Add third-ascension forms for Kiyohime Lancer and Berserker."""
    _seed_builtin_character_presets(conn)


def _migration_027_genshin_character_presets(conn: sqlite3.Connection) -> None:
    """Seed the confirmed Genshin character presets and default outfits."""
    _seed_builtin_character_presets(conn)


def _migration_028_columbina_hair_color(conn: sqlite3.Connection) -> None:
    """Correct Columbina's hair tags to match the official default illustration."""
    preset_id = "builtin_character_genshin_columbina"
    item = character_presets.CHARACTER_PRESETS_BY_ID[preset_id]
    current = conn.execute(
        """
        SELECT version, appearance_tags
        FROM character_appearance_presets
        WHERE preset_id = ?
        ORDER BY version DESC LIMIT 1
        """,
        (preset_id,),
    ).fetchone()
    appearance_tags = json.dumps(item["appearance_tags"], ensure_ascii=False)
    if not current:
        _seed_builtin_character_presets(conn)
        return
    if current["appearance_tags"] == appearance_tags:
        return
    now = now_iso()
    conn.execute(
        """
        INSERT INTO character_appearance_presets (
            preset_id, name, work, category, appearance_tags, clothing_tags,
            expression_tags, note, source, version, enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, '[]', '[]', ?, 'builtin', ?, 1, ?, ?)
        """,
        (
            preset_id,
            item["name"],
            item["work"],
            item["category"],
            appearance_tags,
            "Hair color corrected against the current official default illustration.",
            int(current["version"]) + 1,
            now,
            now,
        ),
    )


def _migration_029_character_outfit_links(conn: sqlite3.Connection) -> None:
    """Separate character identity from default outfits and persist the link."""
    if "outfit_id" not in _table_columns(conn, "character_appearance_presets"):
        conn.execute(
            "ALTER TABLE character_appearance_presets "
            "ADD COLUMN outfit_id TEXT NOT NULL DEFAULT ''"
        )
    _seed_builtin_character_presets(conn)
    now = now_iso()
    for item in character_presets.BUILTIN_CHARACTER_PRESETS:
        appearance_tags = json.dumps(item["appearance_tags"], ensure_ascii=False)
        current = conn.execute(
            """
            SELECT version, appearance_tags, clothing_tags, outfit_id
            FROM character_appearance_presets
            WHERE preset_id = ? AND source = 'builtin'
            ORDER BY version DESC LIMIT 1
            """,
            (item["preset_id"],),
        ).fetchone()
        if (
            current
            and current["appearance_tags"] == appearance_tags
            and current["clothing_tags"] == "[]"
            and current["outfit_id"] == item["outfit_id"]
        ):
            continue
        next_version = int(current["version"]) + 1 if current else 1
        conn.execute(
            """
            INSERT INTO character_appearance_presets (
                preset_id, name, work, category, appearance_tags, clothing_tags,
                expression_tags, outfit_id, note, source, version, enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, '角色', ?, '[]', '[]', ?, ?, 'builtin', ?, 1, ?, ?)
            """,
            (
                item["preset_id"],
                item["name"],
                item["work"],
                appearance_tags,
                item["outfit_id"],
                "角色身份与默认服装已拆分；默认服装由独立 outfit_id 关联。",
                next_version,
                now,
                now,
            ),
        )


def _migration_030_builtin_character_outfit_resync(conn: sqlite3.Connection) -> None:
    """Apply the separation rules to every built-in character catalog entry."""
    _migration_029_character_outfit_links(conn)


def _migration_031_character_visual_corrections(conn: sqlite3.Connection) -> None:
    """Correct Kiyohime horns/eye colors and Virtuosa's eye description."""
    _migration_029_character_outfit_links(conn)


def _migration_032_outfit_sets(conn: sqlite3.Connection) -> None:
    """Add composable outfit sets and seed the initial built-in catalog."""
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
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
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_outfit_presets_lookup
        ON outfit_presets(preset_id, version)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_outfit_presets_filter
        ON outfit_presets(category, source, enabled)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_outfit_preset_items_outfit
        ON outfit_preset_items(outfit_preset_id, layer_order)
        """
    )
    _seed_builtin_outfit_presets(conn)


def _migration_033_character_outfit_set_links(conn: sqlite3.Connection) -> None:
    """Link appearance presets to an immutable outfit-set version."""
    columns = _table_columns(conn, "character_appearance_presets")
    if "outfit_set_id" not in columns:
        conn.execute(
            "ALTER TABLE character_appearance_presets "
            "ADD COLUMN outfit_set_id TEXT NOT NULL DEFAULT ''"
        )
    if "outfit_set_version" not in columns:
        conn.execute(
            "ALTER TABLE character_appearance_presets "
            "ADD COLUMN outfit_set_version INTEGER NOT NULL DEFAULT 0"
        )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_character_appearance_presets_outfit_set
        ON character_appearance_presets(outfit_set_id, version)
        """
    )


def _migration_034_managed_reference_galleries(conn: sqlite3.Connection) -> None:
    """Create a separate repository for managed pose/costume reference assets."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gallery_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL UNIQUE,
            source_directory TEXT NOT NULL,
            import_mode TEXT NOT NULL DEFAULT 'managed',
            manifest_relative_path TEXT NOT NULL DEFAULT '',
            accepted_at TEXT NOT NULL,
            last_synced_at TEXT,
            status TEXT NOT NULL DEFAULT 'empty',
            item_count INTEGER NOT NULL DEFAULT 0,
            warning TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS gallery_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            external_id TEXT NOT NULL,
            source_relative_path TEXT NOT NULL,
            managed_relative_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            width INTEGER NOT NULL,
            height INTEGER NOT NULL,
            format TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            name TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '',
            system TEXT NOT NULL DEFAULT '',
            angle TEXT NOT NULL DEFAULT '',
            group_name TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            search_text TEXT NOT NULL DEFAULT '',
            thumbnail_relative_path TEXT NOT NULL DEFAULT '',
            favorite INTEGER NOT NULL DEFAULT 0,
            last_used_at TEXT,
            use_count INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            imported_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(source_id, external_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gallery_sources_kind_enabled
        ON gallery_sources(kind, enabled)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gallery_assets_kind_status
        ON gallery_assets(kind, status, name)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gallery_assets_source
        ON gallery_assets(source_id, status)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gallery_assets_sha
        ON gallery_assets(sha256)
        """
    )


def _migration_035_gallery_pose_links(conn: sqlite3.Connection) -> None:
    """Link managed pose images to the canonical pose-prompt presets."""
    columns = _table_columns(conn, "gallery_assets")
    if "pose_preset_id" not in columns:
        conn.execute(
            "ALTER TABLE gallery_assets "
            "ADD COLUMN pose_preset_id TEXT NOT NULL DEFAULT ''"
        )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_gallery_assets_pose_preset
        ON gallery_assets(kind, pose_preset_id, status)
        """
    )


def _migration_036_character_identity_tags(conn: sqlite3.Connection) -> None:
    """Separate canonical character identity tags from visual appearance."""
    if "identity_tags" not in _table_columns(conn, "character_appearance_presets"):
        conn.execute(
            "ALTER TABLE character_appearance_presets "
            "ADD COLUMN identity_tags TEXT NOT NULL DEFAULT '[]'"
        )
    rows = conn.execute(
        """
        SELECT id, work, appearance_tags
        FROM character_appearance_presets
        """
    ).fetchall()
    for row in rows:
        identity, appearance = _split_identity_tags(
            [],
            _decode_json_tags(row["appearance_tags"]),
            str(row["work"] or ""),
        )
        conn.execute(
            """
            UPDATE character_appearance_presets
            SET identity_tags = ?, appearance_tags = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(identity, ensure_ascii=False),
                json.dumps(appearance, ensure_ascii=False),
                now_iso(),
                int(row["id"]),
            ),
        )


def _migration_037_draw_review(conn: sqlite3.Connection) -> None:
    """Record post-generation visual review results on the draw record."""
    if "review_json" not in _table_columns(conn, "draw_records"):
        conn.execute(
            "ALTER TABLE draw_records "
            "ADD COLUMN review_json TEXT NOT NULL DEFAULT '{}'"
        )


def _migration_039_character_regions(conn: sqlite3.Connection) -> None:
    """记录角色分区与全图基础强度，保证分区出图可复现。"""
    if "character_regions_json" not in _table_columns(conn, "draw_records"):
        conn.execute(
            "ALTER TABLE draw_records "
            "ADD COLUMN character_regions_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "region_base_strength" not in _table_columns(conn, "draw_records"):
        conn.execute(
            "ALTER TABLE draw_records ADD COLUMN region_base_strength REAL"
        )


def _migration_038_blender_character_assets(conn: sqlite3.Connection) -> None:
    """3D 角色与资产库：角色注册与可追溯的 VRM/PMX 资产版本。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS characters (
            character_id TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            work TEXT NOT NULL DEFAULT '',
            vrm_path TEXT NOT NULL DEFAULT '',
            vrm_sha256 TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS character_assets (
            asset_id TEXT PRIMARY KEY,
            character_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            version TEXT NOT NULL DEFAULT '1',
            path TEXT NOT NULL,
            sha256 TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE (character_id, kind, sha256)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_character_assets_character "
        "ON character_assets(character_id, kind)"
    )


_MIGRATIONS = (
    _migration_001_compat,
    _migration_002_background_jobs,
    _migration_003_video,
    _migration_004_prompt_set_composition,
    _migration_005_preset_asset_workshop,
    _migration_006_prompt_document,
    _migration_007_builtin_character_presets,
    _migration_008_character_preset_expansion,
    _migration_009_girls_frontline_2_character_expansion,
    _migration_010_character_preset_expansion,
    _migration_011_preset_asset_queue_recovery,
    _migration_012_preset_asset_write_leases,
    _migration_013_task_resources_and_activity,
    _migration_014_character_prompt_batches,
    _migration_015_character_prompt_batch_03,
    _migration_016_character_prompt_batch_04,
    _migration_017_character_prompt_batch_05,
    _migration_018_character_prompt_batch_06,
    _migration_019_character_prompt_batch_07,
    _migration_020_character_prompt_batch_08,
    _migration_021_character_prompt_batch_09,
    _migration_022_inpaint,
    _migration_023_fgo_character_presets,
    _migration_024_lady_avalon_first_ascension,
    _migration_025_lady_avalon_second_ascension,
    _migration_026_kiyohime_third_ascension,
    _migration_027_genshin_character_presets,
    _migration_028_columbina_hair_color,
    _migration_029_character_outfit_links,
    _migration_030_builtin_character_outfit_resync,
    _migration_031_character_visual_corrections,
    _migration_032_outfit_sets,
    _migration_033_character_outfit_set_links,
    _migration_034_managed_reference_galleries,
    _migration_035_gallery_pose_links,
    _migration_036_character_identity_tags,
    _migration_037_draw_review,
    _migration_038_blender_character_assets,
    _migration_039_character_regions,
)


def run_migrations() -> None:
    """把 user_version 升到 SCHEMA_VERSION，逐版本执行迁移。"""
    with get_connection() as conn:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        while version < SCHEMA_VERSION:
            _MIGRATIONS[version](conn)
            version += 1
            conn.execute(f"PRAGMA user_version = {version}")


def init_db() -> None:
    with get_connection() as conn:
        conn.executescript(_SCHEMA)
        # 反推缓存：同一张图 + 同一模式命中时直接回放上次结果，避免重复调 LLM。
        prompt_columns = _table_columns(conn, "prompt_agent_records")
        if "image_hash" not in prompt_columns:
            conn.execute("ALTER TABLE prompt_agent_records ADD COLUMN image_hash TEXT")
        if "result_json" not in prompt_columns:
            conn.execute("ALTER TABLE prompt_agent_records ADD COLUMN result_json TEXT")
    run_migrations()


def _seed_builtin_outfit_presets(conn: sqlite3.Connection) -> None:
    for raw in outfit_sets.BUILTIN_OUTFITS:
        normalized = outfit_sets.normalize_outfit_payload(
            {
                **raw,
                "gender_scope": raw.get("gender_scope", "女"),
                "character_scope": raw.get("character_scope", []),
            }
        )
        current = conn.execute(
            """
            SELECT id, version, content_hash
            FROM outfit_presets
            WHERE preset_id = ? AND source = 'builtin'
            ORDER BY version DESC LIMIT 1
            """,
            (raw["preset_id"],),
        ).fetchone()
        if current and current["content_hash"] == normalized["content_hash"]:
            continue
        version = int(current["version"]) + 1 if current else 1
        _insert_outfit_row(
            conn,
            preset_id=str(raw["preset_id"]),
            normalized=normalized,
            source="builtin",
            version=version,
        )
