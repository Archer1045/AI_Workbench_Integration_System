"""绘画 VLM 复核：人数计数、性别计数、质量评分与独立复核。"""

from __future__ import annotations

import base64
import io
import json
import requests
from pathlib import Path
from PIL import Image, UnidentifiedImageError
import config
import database
import task_state
from routers.settings_router import people_guard_enabled, visual_review_enabled
from . import base
from .base import COUNTER_IMAGE_JPEG_QUALITY, COUNTER_IMAGE_MAX_SIDE, OLLAMA_BASE, PEOPLE_GUARD_MIN_COUNT, VLM_COUNT_CONFIDENCE_KEY, VLM_COUNT_MODEL


def _extract_json_object(text: str) -> dict:
    """从 VLM 输出中提取 JSON 对象，兼容代码围栏和前后说明。"""
    cleaned = text.strip().strip("`")
    if cleaned.lower().startswith("json"):
        cleaned = cleaned[4:].strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(cleaned[start : end + 1])


def _json_bool(data: dict, key: str, default: bool | None = None) -> bool | None:
    """宽松解析 VLM JSON 中的布尔字段。"""
    value = data.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "correct", "match", "matches", "1", "是", "正确"}:
            return True
        if lowered in {"false", "no", "wrong", "mismatch", "0", "否", "错误"}:
            return False
    return default


def _review_counts(data: dict) -> tuple[int | None, int | None]:
    """返回逐头清单人数和模型自报总数；清单缺失或损坏时人数为 None。"""
    heads = data.get("heads")
    raw_count = data.get("character_count")
    reported_count: int | None = None
    if isinstance(raw_count, (int, float)) and not isinstance(raw_count, bool):
        reported_count = int(raw_count)
    elif isinstance(raw_count, str) and raw_count.strip().isdigit():
        reported_count = int(raw_count.strip())

    if not isinstance(heads, list):
        return None, reported_count
    if any(not isinstance(head, dict) for head in heads):
        return None, reported_count
    return len(heads), reported_count


def _review_gender_counts(data: dict) -> tuple[int, int, int]:
    """统计逐头清单中的女性、男性和未知性别数量。"""
    heads = data.get("heads")
    if not isinstance(heads, list):
        return 0, 0, 0
    female = 0
    male = 0
    unknown = 0
    for head in heads:
        if not isinstance(head, dict):
            continue
        gender = str(head.get("gender") or "").strip().lower()
        if gender in {"female", "woman", "girl", "f", "女", "女性"}:
            female += 1
        elif gender in {"male", "man", "boy", "m", "男", "男性"}:
            male += 1
        else:
            unknown += 1
    return female, male, unknown


def _head_census_valid(data: dict, require_gender: bool) -> bool:
    """检查逐头清单是否包含可用于复核的坐标、可见度和性别字段。"""
    heads = data.get("heads")
    if not isinstance(heads, list) or not heads:
        return False
    valid_genders = {
        "female",
        "woman",
        "girl",
        "f",
        "女",
        "女性",
        "male",
        "man",
        "boy",
        "m",
        "男",
        "男性",
    }
    valid_visibility = {"full", "partial", "完整", "部分"}
    for head in heads:
        if not isinstance(head, dict):
            return False
        for key in ("x", "y"):
            value = head.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return False
        visibility = str(head.get("visibility") or "").strip().lower()
        if visibility not in valid_visibility:
            return False
        if require_gender:
            gender = str(head.get("gender") or "").strip().lower()
            if gender not in valid_genders:
                return False
    return True


def _counter_head_census_valid(data: dict) -> bool:
    """校验计数模型的逐头清单，兼容模型返回的枚举占位文本。"""
    heads = data.get("heads")
    if not isinstance(heads, list) or not heads:
        return False
    valid_genders = {
        "female",
        "woman",
        "girl",
        "f",
        "女",
        "女性",
        "male",
        "man",
        "boy",
        "m",
        "男",
        "男性",
        "unknown",
        "male/female/unknown",
    }
    valid_visibility = {
        "full",
        "partial",
        "完整",
        "部分",
        "unknown",
        "full/partial",
    }
    for head in heads:
        if not isinstance(head, dict):
            return False
        for key in ("x", "y"):
            value = head.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return False
        gender = str(head.get("gender") or "").strip().lower()
        visibility = str(head.get("visibility") or "").strip().lower()
        if gender not in valid_genders or visibility not in valid_visibility:
            return False
    return True


def _call_ollama_json(
    model: str,
    prompt_text: str,
    encoded_images: list[str],
    num_predict: int,
    timeout: int = 120,
) -> dict:
    """调用 Ollama 视觉模型并解析单个 JSON 对象。"""
    response = requests.post(
        OLLAMA_BASE + "/api/generate",
        json={
            "model": model,
            "prompt": prompt_text,
            "images": encoded_images,
            "stream": False,
            "format": "json",
            "options": {
                "num_predict": num_predict,
                "num_ctx": 8192,
                "temperature": 0.1,
                "top_p": 0.9,
            },
        },
        timeout=timeout,
    )
    response.raise_for_status()
    text = response.json().get("response") or ""
    return _extract_json_object(text)


def _encode_counter_image_object(image) -> str:
    """将计数模型输入缩到稳定尺寸并编码为 JPEG。"""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 依赖安装失败时失败关闭
        raise RuntimeError("缺少 Pillow，无法执行多人图独立计数") from exc

    prepared = image.convert("RGB")
    if max(prepared.size) > COUNTER_IMAGE_MAX_SIDE:
        prepared.thumbnail(
            (COUNTER_IMAGE_MAX_SIDE, COUNTER_IMAGE_MAX_SIDE),
            Image.Resampling.LANCZOS,
        )
    buffer = io.BytesIO()
    prepared.save(
        buffer,
        format="JPEG",
        quality=COUNTER_IMAGE_JPEG_QUALITY,
        optimize=True,
    )
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _encode_counter_image(path: Path) -> str:
    """编码整图计数输入；无法解码的测试或异常数据安全回退原图。"""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as exc:  # pragma: no cover - 依赖安装失败时失败关闭
        raise RuntimeError("缺少 Pillow，无法执行多人图独立计数") from exc

    try:
        with Image.open(path) as source:
            return _encode_counter_image_object(source)
    except UnidentifiedImageError:
        return base64.b64encode(path.read_bytes()).decode("ascii")


def _encode_region_images(path: Path) -> dict[str, str]:
    """把整图按中线拆成左右两个不重叠半区，供独立计数复核。"""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 依赖安装失败时失败关闭
        raise RuntimeError("缺少 Pillow，无法执行多人图局部复核") from exc

    with Image.open(path) as source:
        image = source.convert("RGB")
        width, height = image.size
        if width < 2:
            raise ValueError("图片宽度不足，无法执行左右半区复核")
        split = width // 2
        regions = {
            "left": image.crop((0, 0, split, height)),
            "right": image.crop((split, 0, width, height)),
        }
        encoded: dict[str, str] = {}
        for name, region in regions.items():
            encoded[name] = _encode_counter_image_object(region)
        return encoded


def _counter_prompt(scope: str) -> str:
    """生成不带期望人数提示的独立头数清点提示词。"""
    if scope == "full":
        scope_text = (
            "检查完整图片。逐个列出每个具有独立头部的人物；背景人物、被遮挡人物、"
            "画面边缘只露出头部或部分身体的人物也必须计数，同一个人不能重复列出。"
        )
    else:
        side = "左半区" if scope == "left" else "右半区"
        scope_text = (
            f"这是一张完整图片的{side}。只统计头部中心位于本半区内的人物；"
            "头部中心不在本半区但部分身体进入画面的人物不要计数。"
            "仍然要列出本半区内被遮挡或画面边缘的人物，同一个人不能重复列出。"
        )
    return (
        f"{scope_text}"
        "不要根据常见构图推断人数，只依据当前图片中可辨认的独立头部。"
        "若存在无法确认是否属于同一人的区域，uncertain=true。"
        "gender 和 visibility 必须填写判断结果，不能照抄字段选项。"
        "只输出 JSON："
        '{"heads": [{"x": 数字, "y": 数字, "gender": "male/female/unknown", '
        '"visibility": "full/partial"}], "character_count": 数字, '
        '"count_confident": true/false, "uncertain": true/false}。'
    )


def _independent_count_once(
    model: str,
    encoded_image: str,
    scope: str,
) -> tuple[int | None, str, dict]:
    """调用独立模型清点一次，并对结构异常做一次重试。"""
    last_data: dict = {}
    for attempt in range(2):
        try:
            data = _call_ollama_json(
                model,
                _counter_prompt(scope),
                [encoded_image],
                num_predict=220 if scope == "full" else 180,
            )
        except Exception:
            if attempt == 0:
                continue
            raise

        last_data = data
        count, reported_count = _review_counts(data)
        confident = _json_bool(data, VLM_COUNT_CONFIDENCE_KEY, None)
        uncertain = _json_bool(data, "uncertain", None)
        if count is None or reported_count is None or reported_count != count:
            error = "invalid_payload"
        elif confident is not True:
            error = "not_confident"
        elif uncertain is not False:
            error = "uncertain"
            return count, error, data
        elif not _counter_head_census_valid(data) and count > 0:
            error = "invalid_heads"
        else:
            return count, "", data

        if attempt == 1:
            return count, error, last_data
    return None, "invalid_payload", last_data


def _independent_count(
    model: str,
    encoded_image: str,
    scope: str,
    *,
    allow_uncertain: bool = False,
) -> tuple[int | None, str, dict]:
    """三次独立清点取多数，避免单次 VLM 漏计或幻觉直接放行。"""
    samples: list[tuple[int, dict]] = []
    last_data: dict = {}
    last_error = "invalid_payload"
    last_exception: Exception | None = None
    for _ in range(5):
        if len(samples) >= 3:
            break
        try:
            count, error, data = _independent_count_once(
                model,
                encoded_image,
                scope,
            )
        except Exception as exc:  # noqa: BLE001
            last_exception = exc
            last_error = "request_error"
            continue
        if data:
            last_data = data
        if error and not (
            allow_uncertain and error == "uncertain" and count is not None
        ):
            last_error = error
            continue
        if count is not None:
            samples.append((count, data))

    if len(samples) < 3:
        if last_exception is not None and not samples:
            raise last_exception
        return None, last_error, last_data

    frequencies: dict[int, int] = {}
    for count, _ in samples:
        frequencies[count] = frequencies.get(count, 0) + 1
    count, frequency = max(frequencies.items(), key=lambda item: item[1])
    if frequency < 2:
        return None, "inconsistent_count", last_data
    representative = next(data for sample_count, data in samples if sample_count == count)
    return count, "", representative


def _review_image(
    path: Path,
    expected: int | None,
    prompt: str,
    skip_crops: bool = False,
) -> dict:
    """复核生成图，并用独立计数模型和局部图片做失败关闭式共识校验。"""
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    counter_encoded = _encode_counter_image(path)
    group_review = base._is_group_pose_prompt(prompt)
    detail_model = (
        database.get_setting("vlm_model", config.VLM_MODEL) or config.VLM_MODEL
    )
    if group_review:
        prompt_text = (
            "请逐项判断图片是否准确对应下面的期望构图，重点检查人物总数、"
            "每个角色的位置和姿势、具体动作、插入或接触关系、身体是否分离。"
            "必须先逐个列出每个具有独立头部的人物；背景人物、被遮挡人物、"
            "画面边缘只露出头部或部分身体的人物也必须计数，不能漏掉；"
            "同一个人不能重复列出。character_count 必须等于 heads 数组长度。"
            "必须严格核对提示词要求的女性和男性数量；若某个期望角色没有头部、"
            "只剩身体碎片或被替换成其他性别，必须判定为错误。"
            "整张图必须是一个连续场景；若出现分栏、拼贴或多视角，single_scene=false。"
            "每个人必须有一个头、两条手臂和两条腿；若有克隆、透明身体、重复肢体或融合肢体，"
            "multiple_same 或 anatomy_matches 必须判为错误。"
            f"期望构图：{prompt[:1800]}\n"
            "只输出 JSON："
            '{"heads": [{"x": 数字, "y": 数字, "gender": "male/female", '
            '"visibility": "full/partial"}], "character_count": 数字, '
            '"multiple_same": true/false, '
            '"pose_matches": true/false, "action_matches": true/false, '
            '"composition_matches": true/false, "anatomy_matches": true/false, '
            '"single_scene": true/false, "quality_score": 0到100的整数, '
            '"wrong_reason": "简短原因"}。'
        )
        num_predict = 360
    else:
        prompt_text = (
            "请逐个人物检查图片。先逐个列出每个具有独立头部的人物，包括背景人物、"
            "被遮挡人物和画面边缘部分可见的人物；同一个人不能重复列出。"
            "character_count 必须等于 heads 数组长度。"
            "再判断是否出现多个相同/克隆角色。"
            "只输出 JSON："
            '{"heads": [{"x": 数字, "y": 数字, "gender": "male/female", '
            '"visibility": "full/partial"}], "character_count": 数字, '
            '"multiple_same": true/false}。'
        )
        num_predict = 180
    try:
        data = _call_ollama_json(
            detail_model,
            prompt_text,
            [encoded],
            num_predict=num_predict,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "character_count": None,
            "reported_character_count": None,
            "expected_count": expected,
            "multiple_same": None,
            "pose_ok": None,
            "action_ok": None,
            "composition_ok": None,
            "anatomy_ok": None,
            "single_scene": None,
            "count_consensus": False,
            "count_models": {"detail": detail_model, "counter": VLM_COUNT_MODEL},
            "counter_character_count": None,
            "crop_counts": {},
            "crop_sum": None,
            "review_status": "manual_review",
            "reason": "detail_review_error",
            "message": f"详细视觉复核失败：{str(exc)[:160]}",
            "wrong_reason": str(exc)[:200],
        }

    count, reported_count = _review_counts(data)
    female_count, male_count, unknown_gender_count = _review_gender_counts(data)
    has_gender_heads = female_count + male_count + unknown_gender_count > 0
    expected_female, expected_male = base._expected_gender_counts(prompt)
    multiple = _json_bool(data, "multiple_same", None)
    pose_ok = _json_bool(data, "pose_matches", None) if group_review else None
    action_ok = _json_bool(data, "action_matches", None) if group_review else None
    composition_ok = (
        _json_bool(data, "composition_matches", None) if group_review else None
    )
    anatomy_ok = _json_bool(data, "anatomy_matches", None) if group_review else None
    single_scene = _json_bool(data, "single_scene", None) if group_review else None
    wrong_reason = str(data.get("wrong_reason") or "").strip()[:200]
    quality_score = base._review_quality_score(data)
    ok = True
    message = ""
    reason = ""
    group_fields = (pose_ok, action_ok, composition_ok, anatomy_ok, single_scene)
    if count is None:
        ok = False
        reason = "invalid_review"
        message = "视觉复核未返回有效的逐人头部清单"
    elif reported_count is None or reported_count != count:
        ok = False
        reason = "invalid_review"
        message = "视觉复核自报人数与逐人头部清单不一致"
    elif not _head_census_valid(data, require_gender=group_review):
        ok = False
        reason = "invalid_review"
        message = "视觉复核的头部坐标、可见度或性别字段不完整"
    elif count <= 0:
        ok = False
        reason = "invalid_review"
        message = "视觉复核未识别到有效人物"
    elif multiple is None:
        ok = False
        reason = "invalid_review"
        message = "视觉复核未明确判断是否存在重复角色"
    elif group_review and any(value is None for value in group_fields):
        ok = False
        reason = "invalid_review"
        message = "视觉复核未完整返回姿势、动作、构图、解剖或单场景结论"
    elif expected is not None and count != expected:
        ok = False
        reason = "character_count"
        message = f"提示词期望 {expected} 个角色，图片检测到 {count} 个"
    elif has_gender_heads and expected_female is not None and female_count != expected_female:
        ok = False
        reason = "gender_count"
        message = f"提示词期望 {expected_female} 个女性，图片只检测到 {female_count} 个"
    elif has_gender_heads and expected_male is not None and male_count != expected_male:
        ok = False
        reason = "gender_count"
        message = f"提示词期望 {expected_male} 个男性，图片检测到 {male_count} 个"
    elif multiple is not False:
        ok = False
        reason = "multiple_same"
        message = "图片检测到多个相同角色"
    elif group_review and single_scene is not True:
        ok = False
        reason = "multiple_scenes"
        message = f"图片不是单一连续场景：{wrong_reason or '检测到分栏、拼贴或多视角'}"
    elif group_review and anatomy_ok is not True:
        ok = False
        reason = "anatomy_error"
        message = f"人物解剖结构错误：{wrong_reason or '检测到重复肢体或融合身体'}"
    elif group_review and composition_ok is not True:
        ok = False
        reason = "group_composition"
        message = f"群交构图与提示词不符：{wrong_reason or '角色数量或空间关系错误'}"
    elif group_review and pose_ok is not True:
        ok = False
        reason = "group_pose"
        message = f"群交姿势与提示词不符：{wrong_reason or '角色位置或接触关系错误'}"
    elif group_review and action_ok is not True:
        ok = False
        reason = "group_action"
        message = f"群交动作与提示词不符：{wrong_reason or '动作关系错误'}"

    result = {
        "ok": ok,
        "character_count": count,
        "reported_character_count": reported_count,
        "expected_count": expected,
        "female_count": female_count,
        "male_count": male_count,
        "unknown_gender_count": unknown_gender_count,
        "expected_female_count": expected_female,
        "expected_male_count": expected_male,
        "multiple_same": multiple,
        "pose_ok": pose_ok,
        "action_ok": action_ok,
        "composition_ok": composition_ok,
        "anatomy_ok": anatomy_ok,
        "single_scene": single_scene,
        "quality_score": quality_score,
        "count_consensus": (
            False
            if expected is not None and expected >= PEOPLE_GUARD_MIN_COUNT
            else None
        ),
        "count_models": {"detail": detail_model, "counter": VLM_COUNT_MODEL},
        "counter_character_count": None,
        "crop_counts": {},
        "crop_sum": None,
        "crop_errors": {},
        "review_status": "auto_passed" if ok else "manual_review",
        "wrong_reason": wrong_reason,
        "reason": reason,
        "message": message,
    }
    if not ok or expected is None or expected < PEOPLE_GUARD_MIN_COUNT:
        return result

    try:
        counter_count, counter_error, _ = _independent_count(
            VLM_COUNT_MODEL,
            counter_encoded,
            "full",
        )
    except Exception as exc:  # noqa: BLE001
        result.update(
            ok=False,
            count_consensus=False,
            review_status="manual_review",
            reason="counter_review_error",
            message=f"独立人数复核失败：{str(exc)[:160]}",
            wrong_reason=str(exc)[:200],
        )
        return result

    result["counter_character_count"] = counter_count
    if counter_error or counter_count != expected:
        result.update(
            ok=False,
            count_consensus=False,
            review_status="manual_review",
            reason="independent_count",
            message=(
                f"详细复核为 {count} 人，独立计数为 "
                f"{counter_count if counter_count is not None else '未知'} 人，"
                f"提示词期望 {expected} 人"
            ),
        )
        return result

    if skip_crops:
        # 轻量人数守门只做详细复核与独立计数，不跑左右裁图，省掉两次 VLM 调用。
        result.update(
            ok=True,
            count_consensus=True,
            review_status="auto_passed",
        )
        return result

    crop_counts: dict[str, int | None] = {}
    crop_errors: dict[str, str] = {}
    try:
        region_images = _encode_region_images(path)
    except Exception as exc:  # noqa: BLE001
        crop_errors["regions"] = str(exc)[:160]
    else:
        for name in ("left", "right"):
            try:
                crop_count, crop_error, _ = _independent_count(
                    VLM_COUNT_MODEL,
                    region_images[name],
                    name,
                    allow_uncertain=True,
                )
            except Exception as exc:  # noqa: BLE001
                crop_counts[name] = None
                crop_errors[name] = str(exc)[:160]
                continue
            crop_counts[name] = crop_count
            if crop_error:
                crop_errors[name] = crop_error

    left_count = crop_counts.get("left")
    right_count = crop_counts.get("right")
    crop_sum = (
        left_count + right_count
        if isinstance(left_count, int) and isinstance(right_count, int)
        else None
    )
    result["crop_counts"] = crop_counts
    result["crop_sum"] = crop_sum
    result["crop_errors"] = crop_errors
    if crop_sum is not None and crop_sum < counter_count:
        result.update(
            ok=False,
            count_consensus=False,
            review_status="manual_review",
            reason="crop_count",
            message=(
                f"整图独立计数为 {counter_count} 人，左右半区仅合计为 {crop_sum} 人"
            ),
        )
        return result

    result.update(
        ok=True,
        count_consensus=True,
        review_status="auto_passed",
        reason="",
        message="",
    )
    return result


def _maybe_visual_review(
    image_path: str | None,
    prompt: str,
    for_people_only: bool = False,
) -> dict | None:
    """生成后视觉复核入口：内容复核关闭时，人数守门可单独开启轻量复核。"""
    if not image_path or not Path(image_path).exists():
        return None
    if for_people_only:
        if not people_guard_enabled():
            return None
        light = True
    elif visual_review_enabled():
        light = False
    elif people_guard_enabled():
        # 内容复核关闭而人数守门开启时，自动降级为轻量复核。
        light = True
    else:
        return None
    other_tasks = [task for task in task_state.running_tasks() if task["type"] != "draw"]
    if other_tasks:
        labels = "、".join(task["label"] for task in other_tasks)
        return {
            "ok": False,
            "skipped": True,
            "reason": "review_skipped",
            "message": f"有其他项目正在运行（{labels}），已跳过视觉复核",
        }
    try:
        return _review_image(
            Path(image_path),
            base._expected_count(prompt),
            prompt,
            skip_crops=light,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "reason": "review_error",
            "message": f"视觉复核失败：{str(exc)[:160]}",
            "error": str(exc),
        }
