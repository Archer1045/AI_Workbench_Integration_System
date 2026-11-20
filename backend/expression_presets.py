"""Built-in expression presets for the AI drawing prompt library."""
from __future__ import annotations

from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
CATEGORIES = ("基础情绪", "强烈情绪", "社交表达")
INTENSITIES = ("轻", "中", "强")
CHARACTER_SCOPES = ("通用",)
INTENSITY_VALUES = {"轻": 0.4, "中": 0.7, "强": 1.0}
GAZE_MARKERS = ("gaze", "looking at", "looking away", "glance", "eye contact")
FACE_DETAIL_MARKERS = (
    "blush",
    "tears",
    "teary",
    "sweat",
    "pale face",
    "wrinkled nose",
    "furrowed brows",
    "raised eyebrows",
    "open mouth",
    "flat mouth",
    "trembling lips",
    "quivering lips",
    "pouting",
)


# 表情示意图目录（由 tools/gen_expression_images.py 生成）
IMAGE_DIR = (
    Path(__file__).resolve().parent.parent.parent
    / "记录"
    / "AI绘画表情预设库_2026-10-23"
    / "images"
)
IMAGE_URL_PREFIX = "/api/prompt-agent/expression-images"


def _image_url(preset_id: str, size: str) -> str | None:
    """图片已生成时返回访问地址，否则返回 None（前端显示占位）。"""
    filename = f"expression_{preset_id}_{size}.png"
    if (IMAGE_DIR / filename).exists():
        return f"{IMAGE_URL_PREFIX}/{filename}"
    return None


def _expression_parts(tags: tuple[str, ...]) -> tuple[list[str], list[str], list[str]]:
    gaze: list[str] = []
    face_details: list[str] = []
    expression_tags: list[str] = []
    for tag in tags:
        lowered = tag.lower()
        if any(marker in lowered for marker in GAZE_MARKERS):
            gaze.append(tag)
        elif any(marker in lowered for marker in FACE_DETAIL_MARKERS):
            face_details.append(tag)
        else:
            expression_tags.append(tag)
    return expression_tags, gaze, face_details


def _preset(
    preset_id: str,
    category: str,
    label: str,
    translation: str,
    tags: tuple[str, ...],
    intensity: str,
    aliases: tuple[str, ...] = (),
) -> dict[str, Any]:
    expression_tags, gaze, face_details = _expression_parts(tags)
    return {
        "schema_version": SCHEMA_VERSION,
        "id": f"expression_{preset_id}",
        "category": category,
        "label": label,
        "translation": translation,
        "tags": list(tags),
        "expression_tags": expression_tags,
        "gaze": gaze,
        "face_details": face_details,
        "intensity": intensity,
        "intensity_value": INTENSITY_VALUES[intensity],
        "character_scope": list(CHARACTER_SCOPES),
        "rating": "普通",
        "nsfw": False,
        "source": "builtin",
        "aliases": list(aliases),
        "thumbnail": _image_url(preset_id, "thumb"),
        "image": _image_url(preset_id, "full"),
    }


EXPRESSION_PRESETS: list[dict[str, Any]] = [
    _preset(
        "calm",
        "基础情绪",
        "平静",
        "放松、中性且情绪稳定的面部状态",
        ("calm expression", "relaxed face", "neutral expression", "soft gaze"),
        "轻",
        ("冷静", "中性"),
    ),
    _preset(
        "soft_smile",
        "基础情绪",
        "柔和微笑",
        "闭口、温和且自然的微笑",
        ("soft smile", "gentle smile", "closed mouth", "warm expression"),
        "轻",
        ("微笑", "温柔笑"),
    ),
    _preset(
        "bright_smile",
        "基础情绪",
        "明朗微笑",
        "开朗、眼睛也带笑意的明亮表情",
        ("bright smile", "open smile", "cheerful expression", "smiling eyes"),
        "中",
        ("开心", "开朗"),
    ),
    _preset(
        "shy_blush",
        "基础情绪",
        "害羞脸红",
        "轻微脸红、移开视线的腼腆表情",
        ("blush", "shy expression", "embarrassed smile", "looking away", "averted gaze"),
        "中",
        ("害羞", "腼腆"),
    ),
    _preset(
        "surprised",
        "基础情绪",
        "惊讶",
        "睁大眼睛、眉毛上扬的意外反应",
        ("surprised expression", "wide eyes", "raised eyebrows", "open mouth"),
        "中",
        ("吃惊", "意外"),
    ),
    _preset(
        "angry",
        "基础情绪",
        "生气",
        "皱眉、抿嘴或低声抱怨的克制不悦",
        ("angry expression", "furrowed brows", "frown", "narrowed eyes"),
        "中",
        ("不悦", "生气"),
    ),
    _preset(
        "sleepy",
        "基础情绪",
        "困倦",
        "半睁眼、困意明显的松弛状态",
        ("sleepy expression", "half-closed eyes", "drowsy", "relaxed face"),
        "轻",
        ("困", "想睡"),
    ),
    _preset(
        "crying",
        "基础情绪",
        "哭泣",
        "流泪、嘴角轻颤的悲伤表情",
        ("crying", "tears", "sad expression", "trembling lips"),
        "强",
        ("流泪", "哭"),
    ),
    _preset(
        "smug",
        "社交表达",
        "得意",
        "自信、半眯眼并带一点优越感的笑",
        ("smug smile", "confident expression", "half-lidded eyes", "raised eyebrow"),
        "中",
        ("自信", "骄傲"),
    ),
    _preset(
        "playful",
        "社交表达",
        "俏皮",
        "带玩笑意味、偏头注视的轻松表情",
        ("playful smile", "mischievous grin", "teasing expression", "tilted head"),
        "中",
        ("调皮", "打趣"),
    ),
    _preset(
        "laughing",
        "强烈情绪",
        "开怀大笑",
        "张口大笑、眼睛弯起的高兴状态",
        ("laughing", "open mouth", "closed eyes", "joyful expression", "head tilted back"),
        "强",
        ("大笑", "欢乐"),
    ),
    _preset(
        "furious",
        "强烈情绪",
        "强烈愤怒",
        "咬牙、怒视且表情紧绷的强烈怒意",
        ("furious expression", "gritted teeth", "intense glare", "deep frown"),
        "强",
        ("愤怒", "暴怒"),
    ),
    _preset(
        "scared",
        "强烈情绪",
        "害怕",
        "睁大眼、神色紧张并带有退缩感",
        ("frightened expression", "wide eyes", "trembling", "pale face"),
        "强",
        ("恐惧", "惊恐"),
    ),
    _preset(
        "sad",
        "强烈情绪",
        "悲伤",
        "垂眼、轻皱眉头的低落表情",
        ("sad expression", "downward gaze", "slight frown", "melancholic"),
        "中",
        ("难过", "低落"),
    ),
    _preset(
        "excited",
        "强烈情绪",
        "兴奋",
        "眼睛发亮、笑容明显且充满活力的状态",
        ("excited expression", "sparkling eyes", "wide smile", "energetic"),
        "强",
        ("激动", "兴奋"),
    ),
    _preset(
        "disgusted",
        "强烈情绪",
        "厌恶",
        "皱鼻、眯眼并明显不满意",
        ("disgusted expression", "wrinkled nose", "narrowed eyes", "downturned mouth"),
        "强",
        ("嫌弃", "厌恶"),
    ),
    _preset(
        "gentle",
        "社交表达",
        "温柔",
        "柔和注视、神情安宁并带淡笑",
        ("gentle expression", "tender gaze", "serene face", "soft smile"),
        "轻",
        ("柔善", "安然"),
    ),
    _preset(
        "cold",
        "社交表达",
        "冷漠",
        "面无表情、视线锐利且态度疏离",
        ("cold expression", "expressionless face", "sharp gaze", "flat mouth"),
        "中",
        ("冷淡", "疏离"),
    ),
    _preset(
        "mischievous",
        "社交表达",
        "坏笑",
        "带一点狡黠意味的单边笑",
        ("mischievous grin", "sly expression", "narrowed eyes", "smirk"),
        "中",
        ("狡黠", "腹黑笑"),
    ),
    _preset(
        "confused",
        "社交表达",
        "困惑",
        "偏头、微皱眉并露出不解神情的状态",
        ("confused expression", "puzzled gaze", "tilted head", "furrowed brows"),
        "轻",
        ("疑惑", "不解"),
    ),
    _preset(
        "serious",
        "社交表达",
        "认真",
        "目光专注、面部平稳且意志明确",
        ("serious expression", "focused gaze", "straight face", "determined look"),
        "中",
        ("专注", "坚定"),
    ),
    _preset(
        "relieved",
        "社交表达",
        "释然",
        "紧张消退后轻松微笑并松一口气",
        ("relieved expression", "relaxed smile", "sighing", "softened gaze"),
        "轻",
        ("安心", "松了口气"),
    ),
    _preset(
        "aggrieved",
        "社交表达",
        "委屈",
        "微微嘟嘴、眼眶湿润的受挫表情",
        ("aggrieved expression", "pouting", "teary eyes", "quivering lips"),
        "中",
        ("难过地嘟嘴", "受委屈"),
    ),
    _preset(
        "tearful_smile",
        "基础情绪",
        "含泪微笑",
        "眼含泪水但仍努力微笑的矛盾情绪",
        ("tearful smile", "tears in eyes", "bittersweet expression", "smiling through tears"),
        "强",
        ("破涕为笑", "含泪笑"),
    ),
]

EXPRESSION_PRESETS_BY_ID = {
    str(item["id"]): item for item in EXPRESSION_PRESETS
}
