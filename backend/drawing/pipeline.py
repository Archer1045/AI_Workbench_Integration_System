"""绘画记录与批量/角色管线：批次状态、角色分区管线与记录落库。"""

from __future__ import annotations

import base64
import io
import json
import re
import requests
import threading
import time
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
import config
import database
import task_registry
import task_resources
from comfy_worker import GenerationCancelled
from routers.chat import translate_text
from . import base, guard as people_guard


BATCH_JOBS: dict[str, dict] = {}


BATCH_LOCK = threading.Lock()


ACTIVE_BATCH_LOCK = threading.Lock()


ACTIVE_BATCH_ID: str | None = None


ROLE_DRAW_CANCELS: dict[str, threading.Event] = {}


ROLE_DRAW_LOCK = threading.Lock()


ROLE_REQUEST_ID_RE = re.compile(r"^[0-9a-zA-Z_-]{8,64}$")


def _generate_and_record(
    prompt: str,
    negative_prompt: str,
    width: int,
    height: int,
    steps: int,
    cfg: float,
    model: str,
    loras: list[str],
    seed: int | None,
    batch_id: str | None,
    group_index: int | None,
    image_index: int,
    lora_strength_model: float = config.DRAW_DEFAULT_LORA_STRENGTH_MODEL,
    lora_strength_clip: float = config.DRAW_DEFAULT_LORA_STRENGTH_CLIP,
    lora_strengths: dict | None = None,
    prompt_document_json: str = "{}",
    character_regions: list[dict] | None = None,
    region_base_strength: float | None = None,
    region_mode: str = config.DRAW_REGION_MODE,
    cancel_event: threading.Event | None = None,
) -> dict:
    """生成一张满足人数守门的图，并写入一条数据库记录。"""
    prompt, negative_prompt = base._prepare_prompts(prompt, negative_prompt)
    record_id = database.insert_draw_start(
        prompt,
        translate_text(prompt),
        negative_prompt,
        translate_text(negative_prompt),
        width,
        height,
        steps,
        cfg,
        model,
        loras=loras,
        batch_id=batch_id,
        group_index=group_index,
        lora_anima_turbo=any("anima-turbo" in str(name) for name in loras),
        lora_high_contrast=any("high-contrast" in str(name) for name in loras),
        prompt_document_json=prompt_document_json,
        character_regions_json=json.dumps(character_regions or [], ensure_ascii=False),
        region_base_strength=region_base_strength,
    )
    started = time.time()
    try:
        result, review, guard = people_guard._generate_with_people_guard(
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
        duration = round(time.time() - started, 2)
        database.finish_draw(
            record_id,
            duration,
            result.get("saved_path"),
            result.get("image_url"),
            result.get("seed"),
            "success",
            review_json=(
                json.dumps(review, ensure_ascii=False) if review is not None else None
            ),
        )
        output = {
            **result,
            "record_id": record_id,
            "batch_id": batch_id,
            "group_index": group_index,
            "image_index": image_index,
        }
        if review is not None:
            output["review"] = review
        if guard is not None:
            output["guard"] = guard
        return output
    except Exception as exc:  # noqa: BLE001
        database.finish_draw(
            record_id,
            round(time.time() - started, 2),
            None,
            None,
            None,
            "error",
            str(exc),
        )
        raise


def _run_batch(job_id: str, groups: list[dict], generation_config: dict) -> None:
    """后台线程逐组生成图片并更新进度。"""
    results: list[dict] = []
    done = 0
    error: str | None = None
    try:
        for group_index, group in enumerate(groups):
            for image_index in range(group["count"]):
                if BATCH_JOBS[job_id].get("stop_requested"):
                    break
                result = _generate_and_record(
                    group["prompt"],
                    group.get("negative_prompt", generation_config["negative_prompt"]),
                    generation_config["width"],
                    generation_config["height"],
                    generation_config["steps"],
                    generation_config["cfg"],
                    generation_config["model"],
                    generation_config["loras"],
                    generation_config.get("seed"),
                    job_id,
                    group_index,
                    image_index,
                    generation_config.get(
                        "lora_strength_model",
                        config.DRAW_DEFAULT_LORA_STRENGTH_MODEL,
                    ),
                    generation_config.get(
                        "lora_strength_clip",
                        config.DRAW_DEFAULT_LORA_STRENGTH_CLIP,
                    ),
                    generation_config.get("lora_strengths"),
                    prompt_document_json=group.get("prompt_document_json", "{}"),
                    character_regions=group.get("character_regions"),
                    region_base_strength=generation_config.get("region_base_strength"),
                    region_mode=generation_config.get("region_mode", config.DRAW_REGION_MODE),
                )
                results.append(result)
                done += 1
                with BATCH_LOCK:
                    BATCH_JOBS[job_id]["done"] = done
                    BATCH_JOBS[job_id]["current_group"] = group_index
                    BATCH_JOBS[job_id]["results"] = results
            else:
                continue
            break
    except Exception as exc:  # noqa: BLE001
        error = f"[{base._classify_error(exc)}] {exc}"
    global ACTIVE_BATCH_ID
    with BATCH_LOCK:
            if BATCH_JOBS[job_id].get("stop_requested"):
                BATCH_JOBS[job_id]["status"] = "stopped"
                BATCH_JOBS[job_id]["error"] = "已手动停止"
            else:
                BATCH_JOBS[job_id]["status"] = "error" if error else "done"
                BATCH_JOBS[job_id]["error"] = error
            BATCH_JOBS[job_id]["finished_at"] = database.now_iso()
            BATCH_JOBS[job_id]["done"] = done
            BATCH_JOBS[job_id]["results"] = results
            _persist_job(BATCH_JOBS[job_id])
            task_registry.finish("draw", job_id, BATCH_JOBS[job_id]["status"], BATCH_JOBS[job_id].get("error"))
    with ACTIVE_BATCH_LOCK:
        if ACTIVE_BATCH_ID == job_id:
            ACTIVE_BATCH_ID = None


def _persist_job(job: dict) -> None:
    try:
        database.save_batch_job(job)
    except Exception:
        pass


def _role_pipeline_mask_png(width: int, height: int, region: dict) -> bytes:
    """把分区坐标转成「头肩椭圆」羽化蒙版，供局部重绘使用。

    整条竖矩形会把身体姿势一起重绘，容易改掉底图构图；椭圆只盖住
    分区顶部的脸和头发（长发会垂到肩/胸，所以纵向取 60% 高度），
    身体与互动留给底图。没有分割模型时这是最低成本的近似。
    """
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    x = float(region.get("x") or 0.0)
    y = float(region.get("y") or 0.0)
    width_ratio = float(region.get("w") or 1.0)
    height_ratio = float(region.get("h") or 1.0)
    left = x * width
    top = y * height
    box_width = width_ratio * width
    box_height = height_ratio * height
    center_x = left + box_width / 2
    center_y = top + box_height * 0.29
    radius_x = box_width * 0.48
    radius_y = box_height * 0.33
    draw.ellipse(
        [
            max(0, center_x - radius_x),
            max(0, center_y - radius_y),
            min(width - 1, center_x + radius_x),
            min(height - 1, center_y + radius_y),
        ],
        fill=255,
    )
    image = image.filter(ImageFilter.GaussianBlur(max(12, width // 50)))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _role_position_labels(count: int) -> list[str]:
    """按人数给角色分配从左到右的位置词；四人以内用空间锚点，更多不强行锚定。"""
    if count <= 1:
        return [""] * count
    if count == 2:
        return ["on the left", "on the right"]
    if count == 3:
        return ["on the left", "in the center", "on the right"]
    if count == 4:
        return ["on the far left", "on the left", "on the right", "on the far right"]
    return [""] * count


def _run_role_pipeline(
    prompt: str,
    negative_prompt: str,
    prompt_document_json: str,
    model: str,
    loras: list[str],
    settings: dict,
    regions: list[dict],
    seed: int | None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """角色模式默认纯文本一次构图（渔渔 2026-12-12 十：成功即完成）。

    - text（默认）：纯文本底图，成功即完成，不重绘；
    - regional（实验）：底图带角色区域条件，不重绘；
    - inpaint（可选补救）：底图后按角色逐个局部重绘。
    """
    mode = str(config.DRAW_ROLE_PIPELINE_MODE or "text").strip().lower()
    if mode not in {"text", "regional", "inpaint"}:
        mode = "text"
    if cancel_event is not None and cancel_event.is_set():
        raise GenerationCancelled("role pipeline cancelled")
    if mode == "text":
        # 纯文本模式没有角色分区条件，把各角色外观标签按位置锚定后并入全局提示词：
        # 位置词用 region 中心点排序分配，避免「哪套外观 → 哪个人」随机分配。
        ordered_regions = sorted(
            regions,
            key=lambda region: float(region.get("x", 0.0))
            + float(region.get("w", 0.5)) / 2,
        )
        position_labels = _role_position_labels(len(ordered_regions))
        anchored_tags = []
        for position_label, region in zip(position_labels, ordered_regions):
            region_text = str(region.get("prompt") or "").strip()
            if not region_text:
                continue
            anchored_tags.append(
                f"{position_label}, {region_text}" if position_label else region_text
            )
        text_prompt = ", ".join([prompt, *anchored_tags])
        with task_registry.resource_scope(
            "draw",
            task_resources.for_kind("draw"),
            payload={"mode": "role-text"},
        ):
            base = _generate_and_record(
                text_prompt,
                negative_prompt,
                settings["width"],
                settings["height"],
                settings["steps"],
                settings["cfg"],
                model,
                loras,
                seed,
                None,
                0,
                0,
                settings["lora_strength_model"],
                settings["lora_strength_clip"],
                settings["lora_strengths"],
                prompt_document_json=prompt_document_json,
                cancel_event=cancel_event,
            )
        return {
            **base,
            "role_pipeline": True,
            "role_pipeline_mode": mode,
            "role_applied": 0,
            "role_failed_regions": [],
        }
    if mode == "regional":
        with task_registry.resource_scope(
            "draw",
            task_resources.for_kind("draw"),
            payload={"mode": "role-regional"},
        ):
            base = _generate_and_record(
                prompt,
                negative_prompt,
                settings["width"],
                settings["height"],
                settings["steps"],
                settings["cfg"],
                model,
                loras,
                seed,
                None,
                0,
                0,
                settings["lora_strength_model"],
                settings["lora_strength_clip"],
                settings["lora_strengths"],
                prompt_document_json=prompt_document_json,
                character_regions=regions,
                region_mode=config.DRAW_REGION_MODE,
                cancel_event=cancel_event,
            )
        return {
            **base,
            "role_pipeline": True,
            "role_pipeline_mode": mode,
            "role_applied": len(regions),
            "role_failed_regions": [],
        }
    with task_registry.resource_scope(
        "draw",
        task_resources.for_kind("draw"),
        payload={"mode": "role-base"},
    ):
        base = _generate_and_record(
            prompt,
            negative_prompt,
            settings["width"],
            settings["height"],
            settings["steps"],
            settings["cfg"],
            model,
            loras,
            seed,
            None,
            0,
            0,
            settings["lora_strength_model"],
            settings["lora_strength_clip"],
            settings["lora_strengths"],
            prompt_document_json=prompt_document_json,
            cancel_event=cancel_event,
        )
    current_path = Path(base["saved_path"])
    base_url = f"http://127.0.0.1:{config.BACKEND_PORT}"
    applied = 0
    failed_regions: list[int] = []
    retries = max(0, int(config.DRAW_ROLE_INPAINT_FAILED_RETRY))
    for index, region in enumerate(regions):
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("role pipeline cancelled")
        data = current_path.read_bytes()
        uploaded = requests.post(
            f"{base_url}/api/draw/inpaint/sources",
            files={"file": (current_path.name, data, "image/png")},
            timeout=120,
        )
        uploaded.raise_for_status()
        upload_info = uploaded.json()
        mask_png = _role_pipeline_mask_png(
            int(upload_info["working_width"]),
            int(upload_info["working_height"]),
            region,
        )
        job: dict = {}
        for attempt in range(retries + 1):
            created = requests.post(
                f"{base_url}/api/draw/inpaint/jobs",
                json={
                    "source_id": upload_info["source_id"],
                    "prompt": str(region.get("prompt") or ""),
                    "negative_prompt": negative_prompt,
                    "mask_base64": base64.b64encode(mask_png).decode("ascii"),
                    "denoise": config.DRAW_ROLE_DENOISE,
                    "count": 1,
                    "steps": config.DRAW_ROLE_INPAINT_STEPS,
                    "cfg": settings["cfg"],
                    "seed": seed,
                },
                timeout=120,
            )
            created.raise_for_status()
            job_id = created.json()["job_id"]
            job = {}
            deadline = time.time() + 900
            while time.time() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    # 停止角色管线时顺手取消后台 inpaint 任务；取消失败不阻断停止
                    try:
                        requests.post(
                            f"{base_url}/api/draw/inpaint/jobs/{job_id}/cancel",
                            timeout=10,
                        )
                    except requests.RequestException:
                        pass
                    raise GenerationCancelled("role pipeline cancelled")
                job = requests.get(
                    f"{base_url}/api/draw/inpaint/jobs/{job_id}", timeout=30
                ).json()
                if job.get("status") in {"succeeded", "failed", "cancelled"}:
                    break
                time.sleep(3)
            if job.get("status") == "succeeded":
                break
            if attempt < retries:
                time.sleep(2)
        if job.get("status") != "succeeded":
            failed_regions.append(index)
            continue
        image_url = str((job.get("results") or [{}])[0].get("image_url") or "")
        if not image_url:
            failed_regions.append(index)
            continue
        current_path = config.AI_PRODUCT_DIR / image_url.rsplit("/", 1)[-1]
        applied += 1
    return {
        **base,
        "saved_path": str(current_path),
        "image_url": f"/api/images/{current_path.name}",
        "role_pipeline": True,
        "role_applied": applied,
        "role_failed_regions": failed_regions,
    }
