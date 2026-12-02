"""Layered prompt helpers for pose presets."""
from __future__ import annotations

import re
from typing import Any, Iterable

_COUNT_ONLY_TAG = re.compile(
    r"^(?:exactly\s+)?(?:\d+|one|two|three|four|five|six)\s+"
    r"(?:separate\s+)?(?:people|characters?)$",
    re.IGNORECASE,
)
_QUALITY_ONLY_TAGS = {
    "best quality",
    "high quality",
    "masterpiece",
    "uncensored",
    "anime rendering",
}
_POSE_CONTEXT_TAGS = {
    "consensual",
    "same-age adult partners",
    "female receiver",
    "young-looking adult male",
    "young-looking adult female",
}
_PEOPLE_NUMBER_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
}


def _unique_tags(values: Iterable[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        key = text.casefold()
        if not text or key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _context_rank(tag: str) -> int | None:
    normalized = tag.casefold()
    if normalized == "consensual":
        return 0
    if re.fullmatch(
        r"(?:two|three|four|multiple)\s+adults?|adult characters?",
        normalized,
    ):
        return 1
    if normalized == "same-age adult partners":
        return 2
    if normalized == "female receiver":
        return 3
    if normalized in {"young-looking adult male", "young-looking adult female"}:
        return 4
    return None


def pose_core_tags(preset: dict[str, Any]) -> list[str]:
    """Return a short, stable pose subset while preserving adult/consent context."""
    tags = [
        tag
        for tag in _unique_tags(preset.get("tags") or [])
        if not _COUNT_ONLY_TAG.fullmatch(tag)
        and tag.casefold() not in _QUALITY_ONLY_TAGS
    ]
    signal = [
        tag
        for tag in tags
        if _context_rank(tag) is None
        and tag.casefold() not in _POSE_CONTEXT_TAGS
    ]
    context: list[str] = []
    if any(_context_rank(tag) in {1, 2, 4} for tag in tags):
        context.append("adult characters")
    if any(tag.casefold() == "consensual" for tag in tags):
        context.append("consensual")

    context_length = len(", ".join(context))
    budget = max(0, 76 - context_length - (2 if context else 0))
    selected: list[str] = []
    for tag in signal:
        if len(selected) >= 5:
            break
        candidate = ", ".join([*selected, tag])
        if selected and len(candidate) > budget:
            break
        selected.append(tag)
        if len(candidate) >= budget:
            break
    selected.extend(context)
    if selected:
        return selected

    fallback = str(preset.get("draw_prompt") or "").strip().split(";", 1)[0].strip()
    return [fallback[:180]] if fallback else []


def _people_count(preset: dict[str, Any]) -> int:
    if preset.get("people") == "单人":
        return 1
    if preset.get("people") == "双人":
        return 2
    return len(preset.get("role_slots") or [])


def pose_people_prompt(preset: dict[str, Any]) -> str:
    """用 Danbooru 标准计数标签表达人数。

    2026-11-19 实测：exactly N people / N separate bodies 会诱发多余人物（2 人变 4 人分身），
    exactly one head 会把画面画成无头人台，这些硬计数全部弃用；
    人数改由 1girl / 2girls / 1girl, 1boy 这类标签表达。
    """
    explicit = str(preset.get("people_prompt") or "").strip()
    if explicit:
        return explicit
    count = _people_count(preset)
    if count <= 0:
        return ""
    if count == 1:
        return "solo"
    roles = [str(item) for item in (preset.get("role_slots") or [])]
    girls = sum(1 for role in roles if "女" in role)
    boys = sum(1 for role in roles if "男" in role)
    if girls + boys == 0:
        orientation = str(preset.get("orientation") or "")
        if orientation == "女女":
            girls = count
        elif orientation == "男女":
            girls, boys = 1, count - 1
        else:
            # 无性别信息时给可被 _expected_count 解析的短声明，
            # 避免提示词里完全没有人数、守门整段跳过。
            return f"{count} characters"
    parts = []
    if girls:
        parts.append(f"{girls}girls" if girls > 1 else "1girl")
    if boys:
        parts.append(f"{boys}boys" if boys > 1 else "1boy")
    return ", ".join(parts)


# 躺卧类姿势的关键词（用于追加取景约束，避免横向构图被裁切）
_LYING_TAGS = {
    "lying",
    "lying back",
    "lying down",
    "lying on back",
    "lying on side",
    "lying on stomach",
    "on back",
    "on side",
    "on stomach",
    "prone",
    "supine",
    "face down",
    "all fours",
}
# 卧姿取景约束：横向延展容易被裁，显式要求全身入画。
# 注意不要写具体躺姿（lying on side 等），会和 pose 本身的仰躺/俯卧冲突。
_LYING_FRAMING = "full body in frame, head and feet visible, horizontal composition"


def _needs_lying_framing(tags: Iterable[str]) -> bool:
    lowered = {str(tag).strip().casefold() for tag in tags}
    return bool(lowered & _LYING_TAGS)


def pose_prompt(preset: dict[str, Any], detail: str = "core") -> str:
    tags = (
        pose_core_tags(preset)
        if detail != "full"
        else [
            tag
            for tag in _unique_tags(preset.get("tags") or [])
            if not _COUNT_ONLY_TAG.fullmatch(tag)
        ]
    )
    body_parts = [", ".join(tags)]
    if detail == "full":
        body_parts.append(str(preset.get("draw_prompt") or "").strip())
    # 卧姿追加取景约束（放在姿势之后、角色描述之前）
    if _needs_lying_framing(tags):
        body_parts.append(_LYING_FRAMING)
    body = ", ".join(part for part in body_parts if part)
    people = pose_people_prompt(preset)
    if not people:
        return body
    if people.casefold() in body.casefold():
        return body
    return f"{people}, {body}" if body else people
