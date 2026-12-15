"""绘画人数守门：多人分区、候选挑选、拒绝重试与人数纠偏。"""

from __future__ import annotations

import threading
from pathlib import Path
from fastapi import HTTPException
import config
from comfy_worker import GenerationCancelled
from . import base, review as visual_review
from .base import MAX_GROUP_CANDIDATES, MAX_PEOPLE_GUARD_RETRIES


def _strengthen_people_prompt(prompt: str, expected: int) -> str:
    """为人数或群交姿势不符的重试候选补充构图约束。

    2026-11-19 实测：exactly N people / every character has exactly one head /
    no extra people 这类硬计数会诱发多余的半透明分身，甚至把画面画成无头人台。

    2026-11-24 实测：clear separated silhouettes / opaque bodies / clear gaps
    会把重试候选画成剪影或留白；而 {expected} ... one continuous wide shot
    又会把画面排成 2x2 多格拼图。因此这里只保留"单场景、实心、画清楚"的
    描述，数量与排版词全部去掉。
    """
    suffix = (
        "one single scene, all characters in the same continuous setting, "
        "fully visible and clearly drawn, "
        "preserve every specified character position, contact point, and action"
    )
    return f"{prompt.rstrip(' ,')}, {suffix}"


COLLAGE_NEGATIVE_TAGS = (
    "(collage:1.5), (split screen:1.5), (2x2 grid:1.5), "
    "(multiple panels:1.5), (comic panel:1.5), (picture in picture:1.5)"
)


def _strengthen_negative_prompt(negative_prompt: str) -> str:
    """重试时压制多格拼图：模型会把"多个身体"理解成排版而不是同场景人物。"""
    if "collage" in (negative_prompt or "").lower():
        return negative_prompt
    return f"{(negative_prompt or '').rstrip(' ,')}, {COLLAGE_NEGATIVE_TAGS}"


def _normalize_character_regions(raw) -> list[dict] | None:
    """校验并规整角色分区参数，坐标一律归一化到 0-1。

    分区模式用于双人多角色场景：每个角色只在自己的区域生效，
    避免全局文本编码把两套外观混在一起。
    """
    if not isinstance(raw, list) or not raw:
        return None
    regions: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("prompt") or "").strip()
        if not text:
            continue
        try:
            x = float(item.get("x", 0.0))
            y = float(item.get("y", 0.0))
            w = float(item.get("w", 0.5))
            h = float(item.get("h", 1.0))
            strength = float(item.get("strength", 1.0))
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="character_regions 的坐标与强度必须是数字",
            ) from exc
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > 1.0001 or y + h > 1.0001:
            raise HTTPException(
                status_code=400,
                detail="character_regions 的区域必须落在画面内且宽高大于 0",
            )
        regions.append(
            {"prompt": text, "x": x, "y": y, "w": w, "h": h, "strength": strength}
        )
    return regions or None


_MULTI_VIEW_MARKERS = (    "reflection",
    "mirror",
    "multiple views",
    "character sheet",
    "collage",
    "split screen",
    "two views",
)


def _is_multi_view_prompt(prompt: str) -> bool:
    """判断提示词是否描述镜像、拼图或多视图构图。"""
    lowered = (prompt or "").lower()
    return any(marker in lowered for marker in _MULTI_VIEW_MARKERS)


def _people_count_mismatch(
    review: dict | None,
    expected: int | None,
    prompt: str = "",
) -> bool:
    """判断视觉复核结果是否属于可重试的人数不符。"""
    if expected is None or expected < 1 or not review:
        return False
    if prompt and _is_multi_view_prompt(prompt):
        return False
    if review.get("ok") is not False:
        return False
    count = review.get("character_count")
    return isinstance(count, int) and count != expected


def _group_pose_mismatch(review: dict | None, prompt: str) -> bool:
    """判断视觉复核结果是否明确报告群交姿势或动作不符。"""
    if not base._is_group_pose_prompt(prompt) or not review:
        return False
    if review.get("ok") is not False:
        return False
    return any(
        review.get(key) is False
        for key in ("pose_ok", "action_ok", "composition_ok", "anatomy_ok", "single_scene")
    )


def _multiple_same_mismatch(review: dict | None) -> bool:
    """多人图只要检测到重复/克隆角色，就换 seed 重试。"""
    return bool(review and review.get("ok") is False and review.get("multiple_same") is True)


def _guard_failure_reason(
    review: dict | None,
    expected: int | None,
    prompt: str,
) -> str:
    """返回当前候选未通过守门的原因；通过时返回空字符串。"""
    if _people_count_mismatch(review, expected, prompt):
        reason = review.get("reason") if review else ""
        return str(reason or "character_count")
    if _multiple_same_mismatch(review):
        reason = review.get("reason") if review else ""
        return str(reason or "multiple_same")
    if _group_pose_mismatch(review, prompt):
        reason = review.get("reason") if review else ""
        return str(reason or "group_pose_mismatch")
    if review and review.get("ok") is False:
        reason = review.get("reason") or review.get("message")
        return str(reason or "visual_review_failed")
    return ""


def _discard_rejected_image(result: dict) -> None:
    """移除未通过人数守门的本地候选图，避免无记录孤儿文件。"""
    saved_path = result.get("saved_path")
    if not saved_path:
        return
    try:
        Path(saved_path).unlink(missing_ok=True)
    except OSError:
        pass


def _group_candidate_score(
    review: dict | None,
    expected: int | None,
    prompt: str,
) -> int:
    """给群交候选排序；硬通过优先，随后比较质量分和各守门项。"""
    if not review:
        return -100000
    if review.get("skipped"):
        return -90000

    score = 0
    if review.get("ok") is True:
        score += 100000

    count = review.get("character_count")
    if expected is not None:
        if isinstance(count, int) and count == expected:
            score += 20000
        elif isinstance(count, int):
            score -= 30000

    expected_female, expected_male = base._expected_gender_counts(prompt)
    female_count = review.get("female_count")
    male_count = review.get("male_count")
    if expected_female is not None:
        if isinstance(female_count, int) and female_count == expected_female:
            score += 12000
        elif isinstance(female_count, int):
            score -= 18000
    if expected_male is not None:
        if isinstance(male_count, int) and male_count == expected_male:
            score += 12000
        elif isinstance(male_count, int):
            score -= 18000

    multiple_same = review.get("multiple_same")
    if multiple_same is False:
        score += 12000
    elif multiple_same is True:
        score -= 24000

    if base._is_group_pose_prompt(prompt):
        for key in (
            "pose_ok",
            "action_ok",
            "composition_ok",
            "anatomy_ok",
            "single_scene",
        ):
            value = review.get(key)
            if value is True:
                score += 8000
            elif value is False:
                score -= 16000

    consensus = review.get("count_consensus")
    if consensus is True:
        score += 5000
    elif consensus is False:
        score -= 2000

    if review.get("review_status") == "auto_passed":
        score += 3000
    reason = str(review.get("reason") or "")
    if reason in {
        "detail_review_error",
        "counter_review_error",
        "crop_review_error",
        "invalid_review",
        "review_error",
    }:
        score -= 25000
    return score * 1000 + base._review_quality_score(review)


def _pick_best_group_candidate(
    candidates: list[dict],
    expected: int | None,
    prompt: str,
) -> dict:
    """按质量排序选择群交候选；同分时优先保留较早生成且 seed 更稳定的候选。"""
    return max(
        candidates,
        key=lambda item: (
            _group_candidate_score(item.get("review"), expected, prompt),
            -int(item.get("attempt") or 0),
        ),
    )


def _generate_with_people_guard(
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
) -> tuple[dict, dict | None, dict | None]:
    """生成图片，并在多人提示词人数不符时换 seed 和增强提示重试。"""
    # 分区模式下每个分区就是一个角色，期望人数直接取有效分区数。
    region_count = len(
        [r for r in (character_regions or []) if str(r.get("prompt") or "").strip()]
    )
    expected = region_count if region_count >= 1 else base._expected_count(prompt)
    result = base._generate_with_error_retries(
        prompt,
        negative_prompt,
        width,
        height,
        steps,
        cfg,
        model,
        loras,
        seed,
        lora_strength_model,
        lora_strength_clip,
        lora_strengths,
        character_regions=character_regions,
        region_base_strength=region_base_strength,
        region_mode=region_mode,
        cancel_event=cancel_event,
    )
    review = visual_review._maybe_visual_review(result.get("saved_path"), prompt)
    if expected is None or expected < 1:
        return result, review, None

    guard = {
        "expected_count": expected,
        "attempts": 1,
        "retries": 0,
        "passed": None,
        "strengthened": False,
        "reason": "",
        "pose_ok": None,
        "action_ok": None,
        "composition_ok": None,
    }
    current_seed = seed
    failure_reason = _guard_failure_reason(review, expected, prompt)
    if review and review.get("skipped"):
        guard["passed"] = False
        guard["reason"] = "review_skipped"
        return result, review, guard

    if base._is_group_pose_prompt(prompt) and review is not None:
        candidates = [
            {
                "attempt": 1,
                "result": result,
                "review": review,
                "seed": seed,
            }
        ]
        current_seed = result.get("seed", seed)
        retry_prompt = _strengthen_people_prompt(prompt, expected)
        retry_negative = _strengthen_negative_prompt(negative_prompt)
        for attempt in range(2, MAX_GROUP_CANDIDATES + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise GenerationCancelled("generation cancelled")
            candidate_seed = base._new_retry_seed(current_seed)
            try:
                candidate_result = base._generate_with_error_retries(
                    retry_prompt,
                    retry_negative,
                    width,
                    height,
                    steps,
                    cfg,
                    model,
                    loras,
                    candidate_seed,
                    lora_strength_model,
                    lora_strength_clip,
                    lora_strengths,
                    character_regions=character_regions,
                    region_base_strength=region_base_strength,
                    region_mode=region_mode,
                    cancel_event=cancel_event,
                )
            except GenerationCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                guard.setdefault("candidate_errors", []).append(
                    {"attempt": attempt, "error": str(exc)[:200]}
                )
                break
            candidate_review = visual_review._maybe_visual_review(
                candidate_result.get("saved_path"),
                prompt,
            )
            candidates.append(
                {
                    "attempt": attempt,
                    "result": candidate_result,
                    "review": candidate_review,
                    "seed": candidate_seed,
                }
            )
            current_seed = candidate_result.get("seed", candidate_seed)

        best = _pick_best_group_candidate(candidates, expected, prompt)
        for candidate in candidates:
            if candidate is not best:
                _discard_rejected_image(candidate["result"])

        result = best["result"]
        review = best["review"]
        selected_attempt = int(best["attempt"])
        failure_reason = _guard_failure_reason(review, expected, prompt)
        guard.update(
            attempts=len(candidates),
            retries=max(0, len(candidates) - 1),
            strengthened=selected_attempt > 1,
            passed=review.get("ok") is True if review else False,
            reason="" if guard["passed"] else failure_reason,
            candidate_count=len(candidates),
            selected_attempt=selected_attempt,
            quality_score=base._review_quality_score(review),
        )
        if review:
            for key in (
                "pose_ok",
                "action_ok",
                "composition_ok",
                "anatomy_ok",
                "single_scene",
                "count_consensus",
                "counter_character_count",
                "crop_counts",
                "crop_sum",
                "review_status",
            ):
                if key in review:
                    guard[key] = review.get(key)
        return result, review, guard

    while failure_reason and guard["retries"] < MAX_PEOPLE_GUARD_RETRIES:
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("generation cancelled")
        guard["retries"] += 1
        guard["attempts"] += 1
        guard["strengthened"] = True
        guard["reason"] = failure_reason
        current_seed = base._new_retry_seed(current_seed)
        retry_prompt = _strengthen_people_prompt(prompt, expected)
        retry_negative = _strengthen_negative_prompt(negative_prompt)
        previous_result = result
        try:
            result = base._generate_with_error_retries(
                retry_prompt,
                retry_negative,
                width,
                height,
                steps,
                cfg,
                model,
                loras,
                current_seed,
                lora_strength_model,
                lora_strength_clip,
                lora_strengths,
                character_regions=character_regions,
                cancel_event=cancel_event,
            )
        except GenerationCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            guard["passed"] = False
            guard["retry_error"] = str(exc)
            return previous_result, review, guard
        _discard_rejected_image(previous_result)
        review = visual_review._maybe_visual_review(result.get("saved_path"), prompt)
        failure_reason = _guard_failure_reason(review, expected, prompt)

    if review and isinstance(review.get("ok"), bool):
        guard["passed"] = review.get("ok") is True and not failure_reason
        guard["reason"] = "" if guard["passed"] else failure_reason
    if review:
        for key in (
            "pose_ok",
            "action_ok",
            "composition_ok",
            "count_consensus",
            "counter_character_count",
            "crop_counts",
            "crop_sum",
            "review_status",
        ):
            if key in review:
                guard[key] = review.get(key)
    return result, review, guard
