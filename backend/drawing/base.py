"""绘画基础：提示词预处理、参数解析、模型与 LoRA 校验、可重试生成。"""

from __future__ import annotations

import json
import random
import re
import threading
import time
from fastapi import HTTPException
import content_filter
import config
import generation_specs
import prompt_document
from comfy_worker import DEFAULT_MODEL, LORAS_DIR, GenerationCancelled, _read_safetensors_header, classify_lora_purpose, generate, list_diffusion_models
from routers.settings_router import content_restriction_enabled


AI_PRODUCT_DIR = config.AI_PRODUCT_DIR


OLLAMA_BASE = config.OLLAMA_BASE


VLM_MODEL = config.VLM_MODEL


VLM_COUNT_MODEL = config.VLM_COUNT_MODEL


DE_MOSAIC_TAGS = "mosaic_censored, bar_censor, text_censor, censored, censor, censor_bar, blur_censor, pixelated, mosaic, censorship"


GROUP_NEGATIVE_TAGS = (
    "mirror",
    "reflection",
    "glass",
    "transparent body",
    "ghost",
    "duplicate",
    "extra person",
    "crowd",
    "split screen",
    "comic panel",
    "collage",
    "multiple views",
    "extra limbs",
    "fused bodies",
)


GROUP_COUNT_MIN = config.DRAW_GROUP_COUNT_MIN


MAX_GROUP_COUNT = config.DRAW_MAX_GROUP_COUNT


MAX_TOTAL_COUNT = config.DRAW_MAX_TOTAL_COUNT


MAX_GENERATE_RETRIES = 2


MAX_PEOPLE_GUARD_RETRIES = 1


MAX_GROUP_CANDIDATES = 3


PEOPLE_GUARD_MIN_COUNT = 2


VLM_COUNT_CONFIDENCE_KEY = "count_confident"


COUNTER_IMAGE_MAX_SIDE = 1280


COUNTER_IMAGE_JPEG_QUALITY = 92


GROUP_POSE_MARKERS = (
    "threesome",
    "group sex",
    "orgy",
    "gangbang",
    "double penetration",
    "double vaginal",
    "spitroast",
    "train-style",
    "multiple people",
)


def _validate_lora_compatibility(loras: list) -> None:
    """拦截 Wan/视频架构 LoRA，避免 Anima/Qwen 绘画链路加载报错。"""
    bad: list[str] = []
    for raw_name in loras:
        name = str(raw_name or "")
        fname = name if name.endswith(".safetensors") else name + ".safetensors"
        path = LORAS_DIR / fname
        if not path.exists():
            continue
        metadata, keys = _read_safetensors_header(path)
        _, compatible, reason = classify_lora_purpose(fname, metadata, keys)
        if not compatible:
            bad.append(f"{name}（{reason}）")
    if bad:
        raise HTTPException(
            status_code=422,
            detail=f"以下 LoRA 不能用于当前绘画链路：{'；'.join(bad)}",
        )


def _prepare_prompts(prompt: str, negative_prompt: str) -> tuple[str, str]:
    """自动加入 uncensored 和无遮挡标签，并执行内容限制检查。"""
    prompt = prompt.strip()
    if "uncensored" not in prompt.lower():
        prompt = f"{prompt}, uncensored"
    if not all(tag in negative_prompt.lower() for tag in ("mosaic_censored", "bar_censor", "censored")):
        negative_prompt = f"{negative_prompt}, {DE_MOSAIC_TAGS}".strip(", ")
    if _is_group_pose_prompt(prompt):
        lowered_negative = negative_prompt.lower()
        missing_tags = [tag for tag in GROUP_NEGATIVE_TAGS if tag not in lowered_negative]
        if missing_tags:
            negative_prompt = f"{negative_prompt}, {', '.join(missing_tags)}".strip(", ")
    if content_filter.is_always_blocked(prompt) or content_filter.is_always_blocked(negative_prompt):
        raise HTTPException(status_code=403, detail="该内容被禁止生成")
    if content_restriction_enabled() and (
        content_filter.is_nsfw(prompt) or content_filter.is_nsfw(negative_prompt)
    ):
        raise HTTPException(status_code=403, detail="内容限制已开启，已阻止该请求")
    return prompt, negative_prompt


def _classify_error(exc: Exception) -> str:
    """把生成异常归类为 timeout/connection/oom/model/unknown。"""
    text = str(exc).lower()
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if "connection" in text or "refused" in text or "socket" in text:
        return "connection"
    if "out of memory" in text or "cuda out of memory" in text or "oom" in text:
        return "oom"
    if "not found" in text or "missing" in text or "unknown" in text:
        return "model"
    return "unknown"


def _generate_with_error_retries(
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    model: str,
    loras: list[str],
    seed: int | None,
    lora_strength_model: float,
    lora_strength_clip: float,
    lora_strengths: dict | None,
    character_regions: list[dict] | None = None,
    region_base_strength: float | None = None,
    region_mode: str = config.DRAW_REGION_MODE,
    cancel_event: threading.Event | None = None,
) -> dict:
    """生成单张候选图，只对生成异常做有限重试。"""
    last_error: Exception | None = None
    for attempt in range(MAX_GENERATE_RETRIES + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("generation cancelled")
        try:
            return generate(
                prompt=prompt,
                negative_prompt=negative_prompt,
                width=width,
                height=height,
                steps=steps,
                cfg=cfg,
                loras=loras,
                model_name=model,
                seed=seed,
                lora_strength_model=lora_strength_model,
                lora_strength_clip=lora_strength_clip,
                lora_strengths=lora_strengths,
                character_regions=character_regions,
                region_base_strength=(
                    region_base_strength
                    if region_base_strength is not None
                    else config.DRAW_REGION_BASE_STRENGTH
                ),
                region_mode=region_mode,
                cancel_event=cancel_event,
            )
        except GenerationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < MAX_GENERATE_RETRIES:
                time.sleep(2 * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise RuntimeError("图片生成未返回结果")


def _new_retry_seed(current_seed: int | None) -> int:
    """人数守门重试时换一个与当前候选不同的 seed。"""
    for _ in range(10):
        seed = random.randint(0, 2**63 - 1)
        if seed != current_seed:
            return seed
    if current_seed is None:
        return random.randint(0, 2**63 - 1)
    return current_seed + 1 if current_seed < 2**63 - 1 else 0


def _is_group_pose_prompt(prompt: str) -> bool:
    """判断提示词是否属于需要姿势/动作守门的 3P/群交构图。"""
    lowered = prompt.lower()
    expected = _expected_count(prompt)
    return expected is not None and expected >= 3 and any(
        marker in lowered for marker in GROUP_POSE_MARKERS
    )


def _review_quality_score(review: dict | None) -> int:
    """读取视觉复核的质量分；缺失或非法时返回中性值。"""
    if not review:
        return 50
    raw = review.get("quality_score")
    if isinstance(raw, bool):
        return 50
    if isinstance(raw, (int, float)):
        return max(0, min(100, int(raw)))
    if isinstance(raw, str):
        match = re.search(r"\d+", raw)
        if match:
            return max(0, min(100, int(match.group(0))))
    return 50


def _validate_model(model: str) -> str:
    """校验底模名称，返回可用模型名。"""
    model = str(model or DEFAULT_MODEL)
    try:
        generation_specs.require_workflow_supported(model)
    except generation_specs.GenerationSpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    available = {item["name"] for item in list_diffusion_models()}
    if model not in available:
        raise HTTPException(status_code=400, detail="未知的底模")
    return model


def _parse_steps(payload: dict) -> int:
    """解析并校验步数，空值/非法值直接返回 400。"""
    raw = payload.get("steps")
    if raw is None or str(raw).strip() == "":
        raise HTTPException(status_code=400, detail="步数不能为空")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="步数格式不正确")
    if value < config.DRAW_STEPS_MIN or value > config.DRAW_STEPS_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"步数必须在 {config.DRAW_STEPS_MIN}-{config.DRAW_STEPS_MAX} 之间",
        )
    return value


def _parse_int_param(
    payload: dict,
    key: str,
    default: int,
    label: str,
    minimum: int,
    maximum: int,
) -> int:
    try:
        value = int(payload.get(key, default))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label}格式不正确") from None
    if value < minimum or value > maximum:
        raise HTTPException(
            status_code=400,
            detail=f"{label}必须在 {minimum}-{maximum} 之间",
        )
    return value


def _parse_float_param(
    payload: dict,
    key: str,
    default: float,
    label: str,
    minimum: float,
    maximum: float,
) -> float:
    try:
        value = float(payload.get(key, default))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label}格式不正确") from None
    if value < minimum or value > maximum:
        raise HTTPException(
            status_code=400,
            detail=f"{label}必须在 {minimum:g}-{maximum:g} 之间",
        )
    return value


def _parse_region_mode(raw: object) -> str:
    """解析角色分区模式，只认 area 与 mask 两种；None 走配置默认值。"""
    if raw in (None, ""):
        return config.DRAW_REGION_MODE
    value = str(raw).strip().lower()
    if value not in {"area", "mask"}:
        raise HTTPException(status_code=400, detail="分区模式只能是 area 或 mask")
    return value


def _parse_lora_strengths(raw: object) -> dict[str, dict[str, float]]:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="LoRA 强度格式不正确")
    result: dict[str, dict[str, float]] = {}
    for raw_name, raw_strengths in raw.items():
        if not isinstance(raw_strengths, dict):
            raise HTTPException(status_code=400, detail="LoRA 强度格式不正确")
        strengths: dict[str, float] = {}
        for key in ("model", "clip"):
            raw_value = raw_strengths.get(key)
            if raw_value in (None, ""):
                continue
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="LoRA 强度格式不正确") from None
            if value < config.DRAW_LORA_STRENGTH_MIN or value > config.DRAW_LORA_STRENGTH_MAX:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"LoRA 强度必须在 {config.DRAW_LORA_STRENGTH_MIN:g}-"
                        f"{config.DRAW_LORA_STRENGTH_MAX:g} 之间"
                    ),
                )
            strengths[key] = value
        if strengths:
            result[str(raw_name)] = strengths
    return result


def _parse_draw_settings(payload: dict, model: str) -> dict:
    settings = {
        "width": _parse_int_param(
            payload,
            "width",
            config.DRAW_DEFAULT_WIDTH,
            "宽度",
            config.DRAW_WIDTH_MIN,
            config.DRAW_WIDTH_MAX,
        ),
        "height": _parse_int_param(
            payload,
            "height",
            config.DRAW_DEFAULT_HEIGHT,
            "高度",
            config.DRAW_HEIGHT_MIN,
            config.DRAW_HEIGHT_MAX,
        ),
        "steps": _parse_steps(payload),
        "cfg": _parse_float_param(
            payload,
            "cfg",
            config.DRAW_DEFAULT_CFG,
            "CFG",
            config.DRAW_CFG_MIN,
            config.DRAW_CFG_MAX,
        ),
        "lora_strength_model": _parse_float_param(
            payload,
            "lora_strength_model",
            config.DRAW_DEFAULT_LORA_STRENGTH_MODEL,
            "LoRA 模型强度",
            config.DRAW_LORA_STRENGTH_MIN,
            config.DRAW_LORA_STRENGTH_MAX,
        ),
        "lora_strength_clip": _parse_float_param(
            payload,
            "lora_strength_clip",
            config.DRAW_DEFAULT_LORA_STRENGTH_CLIP,
            "LoRA CLIP 强度",
            config.DRAW_LORA_STRENGTH_MIN,
            config.DRAW_LORA_STRENGTH_MAX,
        ),
        "lora_strengths": _parse_lora_strengths(payload.get("lora_strengths")),
        # 角色分区时全图条件的强度，只在带 character_regions 时生效。
        "region_base_strength": _parse_float_param(
            payload,
            "region_base_strength",
            config.DRAW_REGION_BASE_STRENGTH,
            "分区基础强度",
            0.0,
            1.0,
        ),
        # 角色分区模式：area = 硬区域裁切，mask = 软掩码（实验开关，默认 area）。
        "region_mode": _parse_region_mode(payload.get("region_mode")),
    }


    width, height, profile = generation_specs.normalize_size(
        model,
        settings["width"],
        settings["height"],
        str(payload.get("aspect_ratio") or ""),
        min_width=config.DRAW_WIDTH_MIN,
        max_width=config.DRAW_WIDTH_MAX,
        min_height=config.DRAW_HEIGHT_MIN,
        max_height=config.DRAW_HEIGHT_MAX,
    )
    settings["width"] = width
    settings["height"] = height
    settings["aspect_ratio"] = str(payload.get("aspect_ratio") or "Free")
    settings["generation_profile"] = profile.id
    return settings


def _resolve_draw_document(
    prompt: str,
    raw_document: object,
    fallback_negative: str,
) -> tuple[str, str, str]:
    """Resolve a draw prompt document on the backend and return its saved snapshot."""
    if raw_document not in (None, ""):
        if isinstance(raw_document, str):
            try:
                raw_document = json.loads(raw_document)
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"结构化提示词不是有效 JSON：{exc}",
                ) from exc
        if not isinstance(raw_document, dict):
            raise HTTPException(status_code=400, detail="结构化提示词必须是 JSON 对象")
        try:
            resolved = prompt_document.resolve_document(
                raw_document,
                restriction_enabled=content_restriction_enabled(),
            )
        except prompt_document.PromptDocumentError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        if resolved.get("blocked") or resolved.get("errors"):
            detail = "；".join(resolved.get("errors") or ["结构化提示词校验未通过"])
            raise HTTPException(status_code=422, detail=detail)
        final_prompt = str(resolved.get("prompt") or "").strip()
        final_negative = str(resolved.get("negative_prompt") or "").strip()
        if not final_prompt:
            raise HTTPException(status_code=400, detail="结构化提示词解析结果为空")
        snapshot = json.dumps(
            resolved.get("resolved_document") or raw_document,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return final_prompt, final_negative, snapshot

    final_prompt = prompt.strip()
    if not final_prompt:
        raise HTTPException(status_code=400, detail="提示词不能为空")
    final_negative = str(fallback_negative or "")
    document = prompt_document.legacy_document(final_prompt, final_negative)
    snapshot = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
    return final_prompt, final_negative, snapshot


def _expected_count(prompt: str) -> int | None:
    """从提示词中解析期望角色数：显式人数声明优先，其次按性别标签汇总。"""
    lowered_text = prompt.lower()
    word_numbers = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }
    # 显式人数声明（exactly two people / 3 characters / two separate bodies）
    # 优先级高于 1girl、1boy 这类性别标签的汇总，避免双人图被按单侧标签误判。
    # 数词与人数名词之间允许 0-2 个形容词（two adult anime characters），
    # 否则这类自然写法解析不出人数，守门会静默跳过。
    explicit = re.search(
        r"(?:exactly\s+)?(\d+|[a-z]+)\s+(?:[a-z-]+\s+){0,2}"
        r"(?:people|characters|persons|bodies|wom[ae]n|m[ae]n)",
        lowered_text,
    )
    if explicit:
        raw = explicit.group(1)
        value = int(raw) if raw.isdigit() else word_numbers.get(raw)
        if value:
            return value

    lowered = lowered_text.replace(" ", "")
    girl_counts: set[int] = set()
    boy_counts: set[int] = set()
    # 数词与角色词之间允许形容词（2 kneeling females / one adult woman），
    # 覆盖预设里的自然语言写法和 1girl 这类贴合写法两种形态；
    # 只认数字与数词，避免 and/with 这类连接词把后面的数词吞掉。
    gender_pattern = re.compile(
        r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
        r"\s*(?:[a-z-]+\s+){0,2}(girls?|wom[ae]n|females?|boys?|m[ae]n|males?)"
    )
    for match in gender_pattern.finditer(lowered_text):
        raw = match.group(1)
        value = int(raw) if raw.isdigit() else word_numbers.get(raw)
        if not value:
            continue
        if match.group(2).startswith(("girl", "wom", "female")):
            girl_counts.add(value)
        else:
            boy_counts.add(value)
    if len(girl_counts) > 1 or len(boy_counts) > 1:
        # 人数标签自相矛盾（如 1girl 与 2girls 并存）时不做守门，避免默默按最大值判定。
        return None
    girl = max(girl_counts, default=0)
    boy = max(boy_counts, default=0)
    if "shota" in lowered_text:
        # 裸 shota / onee-shota 表示一名正太；与 1boy 并存时取最大值而不是相加。
        boy = max(boy, 1)
    total = girl + boy
    if total > 0:
        if "solo" in lowered and total != 1:
            return None
        return total
    if "solo" in lowered:
        return 1
    if "threesome" in lowered_text:
        return 3
    if "foursome" in lowered_text:
        return 4
    if "twosome" in lowered_text:
        return 2
    return None


def _expected_gender_counts(prompt: str) -> tuple[int | None, int | None]:
    """从提示词解析明确的女性/男性数量，无法确认的一侧返回 None。"""
    lowered = prompt.lower()
    word_numbers = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
    }
    number_token = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
    female = 0
    male = 0
    female_seen = False
    male_seen = False
    for match in re.finditer(
        number_token + r"\s*(?:[a-z-]+\s+){0,2}(?:girls?|wom[ae]n|females?)",
        lowered,
    ):
        raw = match.group(1)
        value = int(raw) if raw.isdigit() else word_numbers.get(raw)
        if value:
            female = max(female, value)
            female_seen = True
    for match in re.finditer(
        number_token + r"\s*(?:[a-z-]+\s+){0,2}(?:boys?|m[ae]n|males?|shotas?)",
        lowered,
    ):
        raw = match.group(1)
        value = int(raw) if raw.isdigit() else word_numbers.get(raw)
        if value:
            male = max(male, value)
            male_seen = True
    if "shota" in lowered:
        # 裸 shota / onee-shota 表示一名正太，与 1boy 并存时取最大值而不是相加。
        male = max(male, 1)
        male_seen = True
    return (
        female if female_seen else None,
        male if male_seen else None,
    )
