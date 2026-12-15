"""角色外貌预设、服装套装与角色资产。"""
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

def _tag_values(value) -> list[str]:
    if isinstance(value, list):
        parts = [str(item) for item in value]
    else:
        parts = str(value or "").split(",")
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        cleaned = str(part).strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def get_character_appearance(character_name: str, work: str = "") -> dict | None:
    """查询角色外观缓存；名称与作品忽略大小写。"""
    name = str(character_name or "").strip()
    source_work = str(work or "").strip()
    if not name:
        return None
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM character_appearance
            WHERE lower(character_name) = lower(?) AND lower(COALESCE(work, '')) = lower(?)
            """,
            (name, source_work),
        ).fetchone()
    if not row:
        return None
    data = dict(row)
    return {
        "id": data["id"],
        "character_name": data["character_name"],
        "work": data["work"] or "",
        "appearance": _tag_values(data["appearance_tags"]),
        "clothing": _tag_values(data["clothing_tags"]),
        "full_prompt": data["full_prompt"] or "",
        "confidence": float(data["confidence"] or 0),
        "source": data["source"] or "llm",
        "note": data["note"] or "",
        "corrected": bool(data["corrected"]),
        "updated_at": data["updated_at"],
    }


def save_character_appearance(
    character_name: str,
    work: str,
    appearance_tags,
    clothing_tags,
    note: str = "",
    confidence: float = 0,
    source: str = "manual",
    corrected: bool = True,
) -> dict:
    """保存角色外观（生成草稿或人工修正），名称+作品重复时覆盖。"""
    name = str(character_name or "").strip()
    source_work = str(work or "").strip()
    if not name:
        raise ValueError("角色名不能为空")
    appearance = _tag_values(appearance_tags)
    clothing = _tag_values(clothing_tags)
    appearance_text = ", ".join(appearance)
    clothing_text = ", ".join(clothing)
    full_prompt = ", ".join([*appearance, *clothing])
    now = now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO character_appearance (
                character_name, work, appearance_tags, clothing_tags, full_prompt,
                confidence, source, note, corrected, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(character_name, work) DO UPDATE SET
                appearance_tags = excluded.appearance_tags,
                clothing_tags = excluded.clothing_tags,
                full_prompt = excluded.full_prompt,
                confidence = excluded.confidence,
                source = excluded.source,
                note = excluded.note,
                corrected = excluded.corrected,
                updated_at = excluded.updated_at
            """,
            (
                name,
                source_work,
                appearance_text,
                clothing_text,
                full_prompt,
                max(0.0, min(1.0, float(confidence or 0))),
                source,
                str(note or "").strip(),
                1 if corrected else 0,
                now,
                now,
            ),
        )
    return get_character_appearance(name, source_work)


def _decode_json_tags(value) -> list[str]:
    if isinstance(value, list):
        return _tag_values(value)
    try:
        decoded = json.loads(str(value or "[]"))
    except json.JSONDecodeError:
        decoded = str(value or "").split(",")
    return _tag_values(decoded)


_NON_IDENTITY_TAGS = {
    "1girl",
    "1boy",
    "solo",
    "character",
    "original",
    "unknown",
}


def _infer_identity_tag(appearance_tags, work: str) -> list[str]:
    tags = _tag_values(appearance_tags)
    if not str(work or "").strip() or not tags:
        return []
    first = tags[0].strip()
    if (
        not first
        or not first.isascii()
        or any(char.isspace() for char in first)
        or first.casefold() in _NON_IDENTITY_TAGS
    ):
        return []
    return [first]


def _split_identity_tags(
    identity_tags,
    appearance_tags,
    work: str,
) -> tuple[list[str], list[str]]:
    identity = _decode_json_tags(identity_tags)
    appearance = _decode_json_tags(appearance_tags)
    if not identity:
        identity = _infer_identity_tag(appearance, work)
    identity_keys = {tag.casefold() for tag in identity}
    visual = [tag for tag in appearance if tag.casefold() not in identity_keys]
    return identity, visual


def _appearance_preset_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    work = str(data["work"] or "")
    identity, appearance = _split_identity_tags(
        data.get("identity_tags"),
        data["appearance_tags"],
        work,
    )
    return {
        "id": int(data["id"]),
        "preset_id": str(data["preset_id"]),
        "name": str(data["name"]),
        "work": work,
        "category": str(data["category"] or "自由备注"),
        "identity_tags": identity,
        "appearance_tags": appearance,
        "clothing_tags": _decode_json_tags(data["clothing_tags"]),
        "expression_tags": _decode_json_tags(data["expression_tags"]),
        "outfit_id": str(data.get("outfit_id") or ""),
        "outfit_set_id": str(data.get("outfit_set_id") or ""),
        "outfit_set_version": int(data.get("outfit_set_version") or 0),
        "note": str(data["note"] or ""),
        "source": str(data["source"] or "user"),
        "version": int(data["version"] or 1),
        "enabled": bool(data["enabled"]),
        "created_at": str(data["created_at"]),
        "updated_at": str(data["updated_at"]),
    }


def list_character_appearance_presets(
    keyword: str = "",
    category: str = "",
    source: str = "",
    work: str = "",
    enabled: bool | None = None,
) -> list[dict]:
    """返回每个稳定 preset_id 的最新版本。"""
    clauses = [
        """
        p.version = (
            SELECT MAX(p2.version)
            FROM character_appearance_presets p2
            WHERE p2.preset_id = p.preset_id
        )
        """
    ]
    params: list[object] = []
    if keyword.strip():
        like = f"%{keyword.strip()}%"
        clauses.append(
            "(p.name LIKE ? OR p.work LIKE ? OR p.outfit_id LIKE ? "
            "OR p.outfit_set_id LIKE ? OR p.note LIKE ? "
            "OR p.identity_tags LIKE ? OR p.appearance_tags LIKE ? "
            "OR p.clothing_tags LIKE ? OR p.expression_tags LIKE ?)"
        )
        params.extend([like, like, like, like, like, like, like, like, like])
    if category.strip():
        clauses.append("p.category = ?")
        params.append(category.strip())
    if source.strip():
        clauses.append("p.source = ?")
        params.append(source.strip())
    if work.strip():
        clauses.append("p.work = ?")
        params.append(work.strip())
    if enabled is not None:
        clauses.append("p.enabled = ?")
        params.append(1 if enabled else 0)
    where = " AND ".join(clauses)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT p.* FROM character_appearance_presets p
            WHERE {where}
            ORDER BY CASE p.source WHEN 'builtin' THEN 0 ELSE 1 END,
                     p.updated_at DESC, p.id DESC
            """,
            params,
        ).fetchall()
    return [_appearance_preset_row(row) for row in rows]


def list_character_appearance_works() -> list[str]:
    """返回最新版本中全部非空作品名，供筛选器使用。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT p.work
            FROM character_appearance_presets p
            WHERE p.version = (
                SELECT MAX(p2.version)
                FROM character_appearance_presets p2
                WHERE p2.preset_id = p.preset_id
            )
              AND TRIM(COALESCE(p.work, '')) <> ''
            GROUP BY p.work
            ORDER BY p.work COLLATE NOCASE
            """
        ).fetchall()
    return [str(row["work"]) for row in rows]


def get_character_appearance_preset(
    preset_id: str,
    version: int | None = None,
) -> dict | None:
    with get_connection() as conn:
        if version is None:
            row = conn.execute(
                """
                SELECT * FROM character_appearance_presets
                WHERE preset_id = ?
                ORDER BY version DESC LIMIT 1
                """,
                (preset_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM character_appearance_presets
                WHERE preset_id = ? AND version = ?
                """,
                (preset_id, version),
            ).fetchone()
    return _appearance_preset_row(row) if row else None


def create_character_appearance_preset(
    preset_id: str,
    name: str,
    work: str,
    category: str,
    appearance_tags,
    clothing_tags,
    expression_tags,
    identity_tags=None,
    outfit_id: str = "",
    outfit_set_id: str = "",
    outfit_set_version: int = 0,
    note: str = "",
    source: str = "user",
    enabled: bool = True,
) -> dict:
    identity, appearance = _split_identity_tags(
        identity_tags,
        appearance_tags,
        work,
    )
    now = now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO character_appearance_presets (
                preset_id, name, work, category, identity_tags, appearance_tags,
                clothing_tags, expression_tags, outfit_id, outfit_set_id,
                outfit_set_version, note, source, version, enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                preset_id,
                name,
                work,
                category,
                json.dumps(identity, ensure_ascii=False),
                json.dumps(appearance, ensure_ascii=False),
                json.dumps(_tag_values(clothing_tags), ensure_ascii=False),
                json.dumps(_tag_values(expression_tags), ensure_ascii=False),
                str(outfit_id or "").strip(),
                str(outfit_set_id or "").strip(),
                int(outfit_set_version or 0),
                note,
                source,
                1 if enabled else 0,
                now,
                now,
            ),
        )
        row_id = int(cursor.lastrowid)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM character_appearance_presets WHERE id = ?",
            (row_id,),
        ).fetchone()
    return _appearance_preset_row(row)


def update_character_appearance_preset(
    preset_id: str,
    name: str,
    work: str,
    category: str,
    appearance_tags,
    clothing_tags,
    expression_tags,
    identity_tags=None,
    outfit_id: str = "",
    outfit_set_id: str = "",
    outfit_set_version: int = 0,
    note: str = "",
    source: str = "user",
    enabled: bool = True,
) -> dict:
    """写入新版本，历史版本保留。"""
    current = get_character_appearance_preset(preset_id)
    if not current:
        raise KeyError(preset_id)
    identity, appearance = _split_identity_tags(
        identity_tags,
        appearance_tags,
        work,
    )
    now = now_iso()
    next_version = int(current["version"]) + 1
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO character_appearance_presets (
                preset_id, name, work, category, identity_tags, appearance_tags,
                clothing_tags, expression_tags, outfit_id, outfit_set_id,
                outfit_set_version, note, source, version, enabled,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preset_id,
                name,
                work,
                category,
                json.dumps(identity, ensure_ascii=False),
                json.dumps(appearance, ensure_ascii=False),
                json.dumps(_tag_values(clothing_tags), ensure_ascii=False),
                json.dumps(_tag_values(expression_tags), ensure_ascii=False),
                str(outfit_id or "").strip(),
                str(outfit_set_id or "").strip(),
                int(outfit_set_version or 0),
                note,
                source,
                next_version,
                1 if enabled else 0,
                now,
                now,
            ),
        )
        row_id = int(cursor.lastrowid)
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM character_appearance_presets WHERE id = ?",
            (row_id,),
        ).fetchone()
    return _appearance_preset_row(row)


def delete_character_appearance_preset(preset_id: str) -> int:
    with get_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM character_appearance_presets WHERE preset_id = ?",
            (preset_id,),
        )
        return int(cursor.rowcount)


def count_character_appearance_preset_references(preset_id: str) -> dict:
    query = """
        SELECT COUNT(*) FROM {table}
        WHERE EXISTS (
            SELECT 1
            FROM json_tree({table}.prompt_document_json) AS node
            WHERE node.key = 'preset_id' AND node.value = ?
        )
    """
    with get_connection() as conn:
        try:
            prompt_refs = int(
                conn.execute(query.format(table="prompt_sets"), (preset_id,)).fetchone()[0]
            )
            draw_refs = int(
                conn.execute(query.format(table="draw_records"), (preset_id,)).fetchone()[0]
            )
        except sqlite3.OperationalError:
            prompt_refs = _count_json_preset_references(
                conn, "prompt_sets", preset_id
            )
            draw_refs = _count_json_preset_references(
                conn, "draw_records", preset_id
            )
    return {
        "preset_id": preset_id,
        "prompt_sets": prompt_refs,
        "draw_records": draw_refs,
        "total": prompt_refs + draw_refs,
    }


def _count_json_preset_references(
    conn: sqlite3.Connection,
    table: str,
    preset_id: str,
) -> int:
    count = 0
    rows = conn.execute(f"SELECT prompt_document_json FROM {table}").fetchall()
    for row in rows:
        try:
            document = json.loads(row["prompt_document_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if _json_contains_preset_id(document, preset_id):
            count += 1
    return count


def _json_contains_preset_id(value: object, preset_id: str) -> bool:
    if isinstance(value, dict):
        if value.get("preset_id") == preset_id:
            return True
        return any(
            _json_contains_preset_id(item, preset_id) for item in value.values()
        )
    if isinstance(value, list):
        return any(_json_contains_preset_id(item, preset_id) for item in value)
    return False


def _outfit_preset_row(
    row: sqlite3.Row,
    items: list[dict],
) -> dict:
    data = dict(row)
    normalized_items = sorted(items, key=lambda item: int(item.get("order") or 0))
    return {
        "id": str(data["preset_id"]),
        "row_id": int(data["id"]),
        "preset_id": str(data["preset_id"]),
        "name": str(data["name"]),
        "description": str(data.get("description") or ""),
        "category": str(data.get("category") or "用户套装"),
        "gender_scope": str(data.get("gender_scope") or "女"),
        "character_scope": _decode_json_tags(data.get("character_scope_json")),
        "source": str(data.get("source") or "user"),
        "version": int(data.get("version") or 1),
        "enabled": bool(data.get("enabled")),
        "rating": str(data.get("rating") or "普通"),
        "content_hash": str(data.get("content_hash") or ""),
        "prompt": outfit_sets.render_outfit_prompt(normalized_items),
        "items": normalized_items,
        "created_at": str(data["created_at"]),
        "updated_at": str(data["updated_at"]),
    }


def _outfit_item_rows(
    conn: sqlite3.Connection,
    outfit_row_id: int,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM outfit_preset_items
        WHERE outfit_preset_id = ?
        ORDER BY layer_order, id
        """,
        (outfit_row_id,),
    ).fetchall()
    items: list[dict] = []
    for row in rows:
        snapshot = _decode_json_object(row["snapshot_json"])
        colors = _decode_json_object(row["colors_json"])
        items.append(
            {
                "clothing_id": str(row["clothing_id"]),
                "slot": str(row["slot"]),
                "colors": colors,
                "layer_state": str(row["layer_state"] or "完整"),
                "order": int(row["layer_order"] or 0),
                "enabled": bool(row["enabled"]),
                "covers": _decode_json_tags(row["covers_json"]),
                "clothing_version": int(row["clothing_version"] or 1),
                "snapshot": snapshot,
            }
        )
    return items


def _decode_json_object(value) -> dict:
    if isinstance(value, dict):
        return dict(value)
    try:
        decoded = json.loads(str(value or "{}"))
    except (TypeError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _insert_outfit_row(
    conn: sqlite3.Connection,
    *,
    preset_id: str,
    normalized: dict,
    source: str,
    version: int,
) -> int:
    now = now_iso()
    cursor = conn.execute(
        """
        INSERT INTO outfit_presets (
            preset_id, name, description, category, gender_scope,
            character_scope_json, source, version, enabled, rating,
            content_hash, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
        """,
        (
            preset_id,
            normalized["name"],
            normalized["description"],
            normalized["category"],
            normalized["gender_scope"],
            json.dumps(normalized["character_scope"], ensure_ascii=False),
            source,
            version,
            normalized["rating"],
            normalized["content_hash"],
            now,
            now,
        ),
    )
    outfit_row_id = int(cursor.lastrowid)
    for item in normalized["items"]:
        conn.execute(
            """
            INSERT INTO outfit_preset_items (
                outfit_preset_id, clothing_id, slot, colors_json,
                layer_state, layer_order, enabled, covers_json,
                clothing_version, snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                outfit_row_id,
                item["clothing_id"],
                item["slot"],
                json.dumps(item["colors"], ensure_ascii=False, sort_keys=True),
                item["layer_state"],
                int(item["order"]),
                1 if item["enabled"] else 0,
                json.dumps(item["covers"], ensure_ascii=False),
                int(item["clothing_version"]),
                json.dumps(item["snapshot"], ensure_ascii=False, sort_keys=True),
            ),
        )
    return outfit_row_id


def list_outfit_presets(
    *,
    keyword: str = "",
    category: str = "",
    source: str = "",
    enabled: bool | None = None,
    restricted: bool = False,
) -> list[dict]:
    """Return the latest version of every outfit preset."""
    clauses = [
        """
        p.version = (
            SELECT MAX(p2.version) FROM outfit_presets p2
            WHERE p2.preset_id = p.preset_id
        )
        """
    ]
    params: list[object] = []
    if keyword.strip():
        like = f"%{keyword.strip()}%"
        clauses.append(
            "(p.name LIKE ? OR p.description LIKE ? OR p.category LIKE ? "
            "OR p.preset_id LIKE ?)"
        )
        params.extend([like, like, like, like])
    if category.strip():
        clauses.append("p.category = ?")
        params.append(category.strip())
    if source.strip():
        clauses.append("p.source = ?")
        params.append(source.strip())
    if enabled is not None:
        clauses.append("p.enabled = ?")
        params.append(1 if enabled else 0)
    if restricted:
        clauses.append("p.rating <> 'R18'")
    where = " AND ".join(clauses)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT p.* FROM outfit_presets p
            WHERE {where}
            ORDER BY CASE p.source WHEN 'builtin' THEN 0 ELSE 1 END,
                     p.updated_at DESC, p.id DESC
            """,
            params,
        ).fetchall()
        return [
            _outfit_preset_row(row, _outfit_item_rows(conn, int(row["id"])))
            for row in rows
        ]


def get_outfit_preset(
    preset_id: str,
    version: int | None = None,
) -> dict | None:
    with get_connection() as conn:
        if version is None:
            row = conn.execute(
                """
                SELECT * FROM outfit_presets
                WHERE preset_id = ?
                ORDER BY version DESC LIMIT 1
                """,
                (preset_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM outfit_presets
                WHERE preset_id = ? AND version = ?
                """,
                (preset_id, version),
            ).fetchone()
        if not row:
            return None
        return _outfit_preset_row(row, _outfit_item_rows(conn, int(row["id"])))


def list_outfit_preset_versions(preset_id: str) -> list[dict]:
    """Return every immutable saved version of one outfit preset."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM outfit_presets
            WHERE preset_id = ?
            ORDER BY version DESC, id DESC
            """,
            (preset_id,),
        ).fetchall()
        return [
            _outfit_preset_row(row, _outfit_item_rows(conn, int(row["id"])))
            for row in rows
        ]


def create_outfit_preset(
    normalized: dict,
    *,
    preset_id: str | None = None,
    source: str = "user",
) -> dict:
    stable_id = str(preset_id or f"outfit_user_{uuid.uuid4().hex[:12]}").strip()
    normalized = {
        **normalized,
        "name": str(normalized.get("name") or "").strip(),
    }
    if not stable_id or not normalized["name"]:
        raise ValueError("套装 ID 和名称不能为空")
    with get_connection() as conn:
        if conn.execute(
            "SELECT 1 FROM outfit_presets WHERE preset_id = ? LIMIT 1",
            (stable_id,),
        ).fetchone():
            raise ValueError("套装 ID 已存在")
        row_id = _insert_outfit_row(
            conn,
            preset_id=stable_id,
            normalized=normalized,
            source=source,
            version=1,
        )
    preset = get_outfit_preset(stable_id)
    if not preset or preset["row_id"] != row_id:
        raise RuntimeError("套装写入后读取失败")
    return preset


def update_outfit_preset(
    preset_id: str,
    normalized: dict,
) -> dict:
    current = get_outfit_preset(preset_id)
    if not current:
        raise KeyError(preset_id)
    if current["source"] != "user":
        raise PermissionError("内置套装只能另存为副本")
    with get_connection() as conn:
        next_version = int(current["version"]) + 1
        row_id = _insert_outfit_row(
            conn,
            preset_id=preset_id,
            normalized=normalized,
            source="user",
            version=next_version,
        )
    preset = get_outfit_preset(preset_id, next_version)
    if not preset:
        raise RuntimeError("套装更新后读取失败")
    return preset


def rollback_outfit_preset(preset_id: str, version: int) -> dict:
    """Append a new version copied from a historical version."""
    current = get_outfit_preset(preset_id)
    if not current:
        raise KeyError(preset_id)
    if current["source"] != "user":
        raise PermissionError("内置套装只能另存为副本")
    if int(current["version"]) == int(version):
        raise ValueError("已经是最新版本")
    target = get_outfit_preset(preset_id, int(version))
    if not target:
        raise KeyError(f"{preset_id}@{version}")
    with get_connection() as conn:
        next_version = int(current["version"]) + 1
        row_id = _insert_outfit_row(
            conn,
            preset_id=preset_id,
            normalized=target,
            source="user",
            version=next_version,
        )
    preset = get_outfit_preset(preset_id, next_version)
    if not preset or preset["row_id"] != row_id:
        raise RuntimeError("套装回滚后读取失败")
    return preset


def count_outfit_set_references(preset_id: str) -> dict:
    """Count appearance preset versions pinned to an outfit set."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS version_count,
                   COUNT(DISTINCT p.preset_id) AS preset_count
            FROM character_appearance_presets p
            WHERE p.outfit_set_id = ?
            """,
            (preset_id,),
        ).fetchone()
    return {
        "versions": int(row["version_count"] if row else 0),
        "presets": int(row["preset_count"] if row else 0),
    }


def delete_outfit_preset(preset_id: str) -> int:
    current = get_outfit_preset(preset_id)
    if not current:
        return 0
    if current["source"] != "user":
        raise PermissionError("内置套装不能删除")
    references = count_outfit_set_references(preset_id)
    if references["versions"]:
        raise ValueError(
            f"套装仍被 {references['presets']} 个角色外观预设引用，请先解除关联"
        )
    with get_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM outfit_presets WHERE preset_id = ?",
            (preset_id,),
        )
        conn.execute(
            """
            DELETE FROM outfit_preset_items
            WHERE outfit_preset_id NOT IN (SELECT id FROM outfit_presets)
            """
        )
        return int(cursor.rowcount)


def upsert_character(
    character_id: str,
    name: str,
    work: str,
    vrm_path: str,
    vrm_sha256: str,
    metadata: dict | None = None,
) -> None:
    """写入或更新 3D 角色注册记录。"""
    timestamp = now_iso()
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO characters (
                character_id, name, work, vrm_path, vrm_sha256,
                status, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)
            ON CONFLICT(character_id) DO UPDATE SET
                name = excluded.name,
                work = excluded.work,
                vrm_path = excluded.vrm_path,
                vrm_sha256 = excluded.vrm_sha256,
                metadata_json = excluded.metadata_json,
                updated_at = excluded.updated_at
            """,
            (
                character_id,
                name,
                work,
                vrm_path,
                vrm_sha256,
                json.dumps(metadata or {}, ensure_ascii=False),
                timestamp,
                timestamp,
            ),
        )


def register_character_asset(
    character_id: str,
    kind: str,
    path: str,
    sha256: str,
    version: str = "1",
    metadata: dict | None = None,
) -> dict:
    """登记一条角色资产（同角色同类型同哈希幂等）。"""
    timestamp = now_iso()
    asset_id = uuid.uuid4().hex
    with get_connection() as conn:
        existing = conn.execute(
            "SELECT asset_id FROM character_assets "
            "WHERE character_id = ? AND kind = ? AND sha256 = ?",
            (character_id, kind, sha256),
        ).fetchone()
        if existing:
            asset_id = str(existing["asset_id"])
        else:
            conn.execute(
                """
                INSERT INTO character_assets (
                    asset_id, character_id, kind, version, path, sha256,
                    status, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    asset_id,
                    character_id,
                    kind,
                    version,
                    path,
                    sha256,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    timestamp,
                ),
            )
    return {"asset_id": asset_id, "character_id": character_id, "kind": kind, "sha256": sha256}


def list_character_assets(character_id: str) -> list[dict]:
    """按角色查询资产列表（新的在前）。"""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT asset_id, character_id, kind, version, path, sha256, "
            "status, metadata_json, created_at FROM character_assets "
            "WHERE character_id = ? ORDER BY created_at DESC",
            (character_id,),
        ).fetchall()
    return [
        {
            "asset_id": row["asset_id"],
            "character_id": row["character_id"],
            "kind": row["kind"],
            "version": row["version"],
            "path": row["path"],
            "sha256": row["sha256"],
            "status": row["status"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at": row["created_at"],
        }
        for row in rows
    ]
