"""局部重绘：源图/蒙版保存、任务状态与局部重绘生成任务。"""

from __future__ import annotations

import base64
import io
import json
import random
import re
import threading
import time
import uuid
from pathlib import Path
from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
import content_filter
import config
import database
import task_registry
from comfy_worker import generate_inpaint
from routers.chat import translate_text
from routers.settings_router import content_restriction_enabled
from .base import AI_PRODUCT_DIR


INPAINT_SOURCE_DIR = AI_PRODUCT_DIR / "inpaint" / "sources"


INPAINT_MASK_DIR = AI_PRODUCT_DIR / "inpaint" / "masks"


INPAINT_JOBS: dict[str, dict] = {}


INPAINT_LOCK = threading.Lock()


INPAINT_MAX_SOURCE_BYTES = 20 * 1024 * 1024


INPAINT_MAX_SIDE = 4096


INPAINT_MIN_SIDE = 64


INPAINT_MAX_MASK_BASE64 = 30 * 1024 * 1024


INPAINT_SOURCE_RE = re.compile(r"^src_[0-9a-f]{32}$")


def _inpaint_source_path(source_id: str) -> Path:
    if not INPAINT_SOURCE_RE.match(source_id):
        raise HTTPException(status_code=404, detail="参考图不存在")
    path = (INPAINT_SOURCE_DIR / f"{source_id}.png").resolve()
    if INPAINT_SOURCE_DIR.resolve() not in path.parents:
        raise HTTPException(status_code=404, detail="参考图不存在")
    return path


def _inpaint_source_meta_path(source_id: str) -> Path:
    return _inpaint_source_path(source_id).with_suffix(".json")


def _read_inpaint_source_meta(source_id: str) -> dict | None:
    path = _inpaint_source_meta_path(source_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _validate_inpaint_text(text: str) -> None:
    if content_filter.is_always_blocked(text):
        raise HTTPException(status_code=403, detail="该内容被禁止生成")
    if content_restriction_enabled() and content_filter.is_nsfw(text):
        raise HTTPException(status_code=403, detail="内容限制已开启，已阻止该请求")


def _normalize_inpaint_source(data: bytes) -> tuple[Image.Image, dict]:
    if len(data) > INPAINT_MAX_SOURCE_BYTES:
        raise HTTPException(status_code=413, detail="参考图不能超过 20 MB")
    try:
        with Image.open(io.BytesIO(data)) as opened:
            fmt = (opened.format or "").upper()
            if fmt not in {"PNG", "JPEG", "WEBP"}:
                raise HTTPException(status_code=400, detail="参考图只支持 PNG/JPEG/WebP")
            opened.load()
            image = ImageOps.exif_transpose(opened).copy()
            had_alpha = image.mode in {"RGBA", "LA"} or "transparency" in image.info
            if had_alpha:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError):
        raise HTTPException(status_code=400, detail="参考图格式无法识别") from None

    original_width, original_height = image.size
    if min(original_width, original_height) < INPAINT_MIN_SIDE:
        raise HTTPException(status_code=400, detail="参考图最短边不能小于 64 px")
    if max(original_width, original_height) > INPAINT_MAX_SIDE:
        raise HTTPException(status_code=413, detail="参考图最长边不能超过 4096 px")
    working_width = (original_width // 8) * 8
    working_height = (original_height // 8) * 8
    if min(working_width, working_height) < INPAINT_MIN_SIDE:
        raise HTTPException(status_code=400, detail="参考图裁到 8 的倍数后小于 64 px")
    working = image.crop((0, 0, working_width, working_height))
    return working, {
        "width": working_width,
        "height": working_height,
        "working_width": working_width,
        "working_height": working_height,
        "original_width": original_width,
        "original_height": original_height,
        "had_alpha": had_alpha,
        "created_at": database.now_iso(),
    }


def _create_inpaint_source(data: bytes) -> tuple[str, Path, dict]:
    working, meta = _normalize_inpaint_source(data)
    source_id = f"src_{uuid.uuid4().hex}"
    INPAINT_SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    path = _inpaint_source_path(source_id)
    working.save(path, format="PNG")
    meta["source_id"] = source_id
    _inpaint_source_meta_path(source_id).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return source_id, path, meta


def _resolve_inpaint_source(payload: dict) -> tuple[str, Path, int, int, int | None]:
    source_id = str(payload.get("source_id") or "").strip()
    raw_record = payload.get("source_record_id")
    if source_id and raw_record not in (None, ""):
        raise HTTPException(status_code=400, detail="source_id 和 source_record_id 只能二选一")
    if source_id:
        path = _inpaint_source_path(source_id)
        meta = _read_inpaint_source_meta(source_id)
        if not path.exists() or not meta:
            raise HTTPException(status_code=404, detail="参考图不存在")
        return (
            source_id,
            path,
            int(meta.get("working_width") or meta.get("width") or 0),
            int(meta.get("working_height") or meta.get("height") or 0),
            None,
        )
    if raw_record in (None, ""):
        raise HTTPException(status_code=400, detail="必须提供 source_id 或 source_record_id")
    try:
        record_id = int(raw_record)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="source_record_id 格式不正确") from None
    record = database.get_draw_image(record_id)
    if not record or not record.get("image_path"):
        raise HTTPException(status_code=404, detail="来源图片记录不存在")
    image_path = Path(str(record["image_path"])).resolve()
    if AI_PRODUCT_DIR.resolve() not in image_path.parents:
        raise HTTPException(status_code=400, detail="来源图片不在允许目录内")
    try:
        data = image_path.read_bytes()
    except OSError:
        raise HTTPException(status_code=404, detail="来源图片文件不存在") from None
    created_id, path, meta = _create_inpaint_source(data)
    return (
        created_id,
        path,
        int(meta["working_width"]),
        int(meta["working_height"]),
        record_id,
    )


def _decode_inpaint_mask(raw: object, width: int, height: int) -> Image.Image:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="mask 不能为空")
    if text.startswith("data:"):
        if "," not in text:
            raise HTTPException(status_code=400, detail="mask data URL 格式不正确")
        text = text.split(",", 1)[1]
    if len(text) > INPAINT_MAX_MASK_BASE64:
        raise HTTPException(status_code=413, detail="mask 数据过大")
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="mask base64 解码失败") from None
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if (opened.format or "").upper() != "PNG":
                raise HTTPException(status_code=400, detail="mask 必须是 PNG")
            mask = opened.convert("L")
    except HTTPException:
        raise
    except (UnidentifiedImageError, OSError):
        raise HTTPException(status_code=400, detail="mask 格式无法识别") from None
    if mask.size != (width, height):
        raise HTTPException(
            status_code=400,
            detail=f"mask 尺寸必须是 {width}x{height}，当前为 {mask.size[0]}x{mask.size[1]}",
        )
    if mask.getbbox() is None:
        raise HTTPException(status_code=400, detail="mask 不能为空白")
    return mask


def _public_inpaint_job(job: dict) -> dict:
    status = str(job.get("status") or "failed")
    error = job.get("error")
    results = job.get("results") or []
    first_result = results[0] if results else {}
    error_obj = None
    if error:
        error_obj = {
            "code": str(job.get("error_code") or ("CANCELLED" if status == "cancelled" else "INPAINT_FAILED")),
            "message": str(error),
        }
    return {
        "job_id": str(job.get("job_id") or job.get("batch_id") or ""),
        "status": status,
        "progress": {
            "completed": int(job.get("done") or 0),
            "total": int(job.get("total") or 0),
        },
        "source_id": job.get("source_id") or first_result.get("source_id"),
        "width": job.get("width") or first_result.get("width"),
        "height": job.get("height") or first_result.get("height"),
        "results": results,
        "error": error_obj,
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
    }


def _persist_inpaint_job(job: dict) -> None:
    job_id = str(job.get("job_id") or job.get("batch_id") or "")
    if not job_id:
        return
    try:
        database.save_batch_job(
            {
                "batch_id": job_id,
                "status": job.get("status"),
                "total": int(job.get("total") or 0),
                "done": int(job.get("done") or 0),
                "current_group": 0,
                "results": job.get("results") or [],
                "error": job.get("error"),
                "created_at": job.get("created_at"),
                "finished_at": job.get("finished_at"),
                "stop_requested": bool(job.get("stop_requested")),
                "mode": "inpaint",
            }
        )
    except Exception:
        pass


def _cleanup_inpaint_inputs(job: dict) -> None:
    for name in (job.get("comfy_source_name"), job.get("comfy_mask_name")):
        if not name:
            continue
        try:
            (config.COMFY_INPUT_DIR / str(name)).unlink(missing_ok=True)
        except OSError:
            pass


def _run_inpaint_job(job_id: str) -> None:
    """后台执行一次局部重绘（inpaint）任务，逐张生成并落库。

    job 不存在时直接返回；每张 seed 在基础 seed 上递增（无基础 seed 则随机）；
    循环每轮先看 stop_requested，置位则中止后续张数；
    每条结果用 insert_draw_start 记录，edit_mode 固定 inpaint。
    """
    job = INPAINT_JOBS.get(job_id)
    if not job:
        return
    job["status"] = "running"
    _persist_inpaint_job(job)
    error_code: str | None = None
    error: str | None = None
    try:
        for index in range(int(job["total"])):
            if job.get("stop_requested"):
                break
            base_seed = job.get("seed")
            seed = (
                min(config.DRAW_SEED_MAX, int(base_seed) + index)
                if base_seed is not None
                else random.randint(0, config.DRAW_SEED_MAX)
            )
            edit_params = {
                "source_id": job["source_id"],
                "grow": job["grow"],
                "feather": job["feather"],
                "count": job["total"],
                "model": job["model"],
                "loras": job["loras"],
                "lora_strengths": job["lora_strengths"],
                "seed": seed,
            }
            record_id = database.insert_draw_start(
                job["prompt"],
                translate_text(job["prompt"]),
                job["negative_prompt"],
                translate_text(job["negative_prompt"]),
                job["width"],
                job["height"],
                job["steps"],
                job["cfg"],
                job["model"],
                lora_anima_turbo=any("anima-turbo" in str(name) for name in job["loras"]),
                lora_high_contrast=any("high-contrast" in str(name) for name in job["loras"]),
                loras=job["loras"],
                group_index=index,
                prompt_document_json=job["prompt_document_json"],
                edit_mode="inpaint",
                source_record_id=job.get("source_record_id"),
                source_image_path=job["source_path"],
                mask_image_path=job["mask_path"],
                masked_prompt=job["masked_prompt"],
                inpaint_denoise=job["denoise"],
                edit_params_json=json.dumps(edit_params, ensure_ascii=False),
            )
            started = time.time()
            try:
                result = generate_inpaint(
                    source_image=job["comfy_source_name"],
                    mask_image=job["comfy_mask_name"],
                    prompt=job["prompt"],
                    negative_prompt=job["negative_prompt"],
                    masked_prompt=job["masked_prompt"],
                    model_name=job["model"],
                    loras=job["loras"],
                    seed=seed,
                    steps=job["steps"],
                    cfg=job["cfg"],
                    denoise=job["denoise"],
                    grow=job["grow"],
                    feather=job["feather"],
                    lora_strength_model=job["lora_strength_model"],
                    lora_strength_clip=job["lora_strength_clip"],
                    lora_strengths=job["lora_strengths"],
                    cancel_event=job.get("cancel_event"),
                )
                elapsed_ms = int((time.time() - started) * 1000)
                database.finish_draw(
                    record_id,
                    round(elapsed_ms / 1000, 2),
                    result.get("saved_path"),
                    result.get("image_url"),
                    result.get("seed"),
                    "success",
                )
                job["results"].append(
                    {
                        "record_id": record_id,
                        "image_url": result.get("image_url"),
                        "seed": result.get("seed"),
                        "denoise": job["denoise"],
                        "width": job["width"],
                        "height": job["height"],
                        "source_id": job["source_id"],
                        "elapsed_ms": elapsed_ms,
                    }
                )
                job["done"] = index + 1
                _persist_inpaint_job(job)
            except Exception as exc:  # noqa: BLE001
                message = "任务已取消" if job.get("stop_requested") else str(exc)
                database.finish_draw(
                    record_id,
                    round(time.time() - started, 2),
                    None,
                    None,
                    None,
                    "error",
                    message,
                )
                raise
    except Exception as exc:  # noqa: BLE001
        error_code = "INPAINT_FAILED"
        error = str(exc)
    finally:
        if job.get("stop_requested"):
            job["status"] = "cancelled"
            job["error"] = "已手动停止"
            job["error_code"] = "CANCELLED"
        elif error:
            job["status"] = "failed"
            job["error"] = error
            job["error_code"] = error_code
        else:
            job["status"] = "succeeded"
            job["error"] = None
            job["error_code"] = None
        job["finished_at"] = database.now_iso()
        _persist_inpaint_job(job)
        try:
            registry_status = {
                "succeeded": "done",
                "failed": "error",
                "cancelled": "cancelled",
                "interrupted": "interrupted",
            }.get(job["status"], job["status"])
            task_registry.finish("draw", job_id, registry_status, job.get("error"))
        except Exception:
            pass
        _cleanup_inpaint_inputs(job)
