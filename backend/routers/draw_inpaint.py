"""图生图与局部重绘路由。"""

from __future__ import annotations

import threading
import time
import uuid
from fastapi import Body, File, HTTPException, UploadFile
from fastapi.responses import Response
import config
import database
import task_registry
import task_resources
from comfy_worker import generate_img2img
from fastapi import APIRouter
from drawing import base, inpaint
from routers import draw_models

router = APIRouter()


@router.post("/api/draw/img2img")
def create_img2img(payload: dict = Body(...)):
    """整图 img2img：拿一张参考图当底，按 prompt 重绘整张，denoise 控制偏离程度。"""
    source_id, source_path, width, height, source_record_id = inpaint._resolve_inpaint_source(payload)
    prompt, negative_prompt, prompt_document_json = base._resolve_draw_document(
        str(payload.get("prompt") or ""),
        payload.get("prompt_document"),
        str(payload.get("negative_prompt") or ""),
    )
    prompt, negative_prompt = base._prepare_prompts(prompt, negative_prompt)
    model = base._validate_model(payload.get("model"))
    loras = draw_models._ensure_turbo_lora(payload.get("loras") or [])
    base._validate_lora_compatibility(loras)
    try:
        denoise = float(payload.get("denoise", 0.6))
        steps = int(payload.get("steps", config.DRAW_DEFAULT_STEPS))
        cfg = float(payload.get("cfg", config.DRAW_DEFAULT_CFG))
        lora_strength_model = float(payload.get("lora_strength_model", config.DRAW_DEFAULT_LORA_STRENGTH_MODEL))
        lora_strength_clip = float(payload.get("lora_strength_clip", config.DRAW_DEFAULT_LORA_STRENGTH_CLIP))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="重绘参数格式不正确") from None
    if denoise < 0.2 or denoise > 1.0:
        raise HTTPException(status_code=400, detail="denoise 必须在 0.2-1.0 之间")
    if steps < 1 or steps > 60:
        raise HTTPException(status_code=400, detail="步数必须在 1-60 之间")
    if cfg < 0 or cfg > 30:
        raise HTTPException(status_code=400, detail="CFG 必须在 0-30 之间")
    raw_seed = payload.get("seed")
    seed = None
    if raw_seed not in (None, ""):
        try:
            seed = int(raw_seed)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="seed 格式不正确") from None
        if seed < config.DRAW_SEED_MIN or seed > config.DRAW_SEED_MAX:
            raise HTTPException(status_code=400, detail="seed 超出允许范围")

    job_id = f"i2i_{uuid.uuid4().hex}"
    config.COMFY_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    comfy_source_name = f"{job_id}_source.png"
    (config.COMFY_INPUT_DIR / comfy_source_name).write_bytes(source_path.read_bytes())

    started = time.time()
    result = generate_img2img(
        source_image=comfy_source_name,
        prompt=prompt,
        negative_prompt=negative_prompt,
        model_name=model,
        loras=loras,
        seed=seed,
        steps=steps,
        cfg=cfg,
        denoise=denoise,
        lora_strength_model=lora_strength_model,
        lora_strength_clip=lora_strength_clip,
        lora_strengths=base._parse_lora_strengths(payload.get("lora_strengths")),
    )
    elapsed = round(time.time() - started, 2)
    return {
        "job_id": job_id,
        "source_id": source_id,
        "source_record_id": source_record_id,
        "width": width,
        "height": height,
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "denoise": denoise,
        "steps": steps,
        "cfg": cfg,
        "elapsed": elapsed,
        **result,
    }


@router.post("/api/draw/inpaint/sources")
def upload_inpaint_source(file: UploadFile = File(...)):
    data = file.file.read(inpaint.INPAINT_MAX_SOURCE_BYTES + 1)
    if len(data) > inpaint.INPAINT_MAX_SOURCE_BYTES:
        raise HTTPException(status_code=413, detail="参考图不能超过 20 MB")
    source_id, _, meta = inpaint._create_inpaint_source(data)
    return {
        "source_id": source_id,
        "width": meta["original_width"],
        "height": meta["original_height"],
        "working_width": meta["working_width"],
        "working_height": meta["working_height"],
        "preview_url": f"/api/draw/inpaint/sources/{source_id}/preview",
    }


@router.get("/api/draw/inpaint/sources/{source_id}/preview")
def inpaint_source_preview(source_id: str):
    path = inpaint._inpaint_source_path(source_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="参考图不存在")
    return Response(path.read_bytes(), media_type="image/png")


@router.post("/api/draw/inpaint/jobs", status_code=202)
def create_inpaint_job(payload: dict = Body(...)):
    source_id, source_path, width, height, source_record_id = inpaint._resolve_inpaint_source(payload)
    prompt, negative_prompt, prompt_document_json = base._resolve_draw_document(
        str(payload.get("prompt") or ""),
        payload.get("prompt_document"),
        str(payload.get("negative_prompt") or ""),
    )
    prompt, negative_prompt = base._prepare_prompts(prompt, negative_prompt)
    masked_prompt = str(payload.get("masked_prompt") or "").strip() or prompt
    inpaint._validate_inpaint_text(masked_prompt)
    model = base._validate_model(payload.get("model"))
    loras = draw_models._ensure_turbo_lora(payload.get("loras") or [])
    base._validate_lora_compatibility(loras)

    try:
        count = int(payload.get("count", 2))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="候选数格式不正确") from None
    if count < 1 or count > 4:
        raise HTTPException(status_code=400, detail="候选数必须在 1-4 之间")
    raw_seed = payload.get("seed")
    if raw_seed in (None, ""):
        seed = None
    else:
        try:
            seed = int(raw_seed)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="seed 格式不正确") from None
        if seed < config.DRAW_SEED_MIN or seed > config.DRAW_SEED_MAX:
            raise HTTPException(status_code=400, detail="seed 超出允许范围")
    try:
        steps = int(payload.get("steps", config.DRAW_DEFAULT_STEPS))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="步数格式不正确") from None
    if steps < 1 or steps > 60:
        raise HTTPException(status_code=400, detail="步数必须在 1-60 之间")
    try:
        cfg = float(payload.get("cfg", config.DRAW_DEFAULT_CFG))
        denoise = float(payload.get("denoise", 0.75))
        grow = int(payload.get("grow", 12))
        feather = int(payload.get("feather", 8))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="重绘参数格式不正确") from None
    if cfg < 0 or cfg > 30:
        raise HTTPException(status_code=400, detail="CFG 必须在 0-30 之间")
    if denoise < 0.2 or denoise > 1.0:
        raise HTTPException(status_code=400, detail="denoise 必须在 0.2-1.0 之间")
    if grow < 0 or grow > 64 or feather < 0 or feather > 64:
        raise HTTPException(status_code=400, detail="grow/feather 必须在 0-64 之间")

    mask = inpaint._decode_inpaint_mask(payload.get("mask_base64"), width, height)
    lora_strengths = base._parse_lora_strengths(payload.get("lora_strengths"))
    job_id = f"inp_{uuid.uuid4().hex}"
    inpaint.INPAINT_MASK_DIR.mkdir(parents=True, exist_ok=True)
    mask_path = inpaint.INPAINT_MASK_DIR / f"{job_id}_mask.png"
    mask.save(mask_path, format="PNG")
    config.COMFY_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    comfy_source_name = f"{job_id}_source.png"
    comfy_mask_name = f"{job_id}_mask.png"
    (config.COMFY_INPUT_DIR / comfy_source_name).write_bytes(source_path.read_bytes())
    (config.COMFY_INPUT_DIR / comfy_mask_name).write_bytes(mask_path.read_bytes())

    job = {
        "job_id": job_id,
        "status": "queued",
        "total": count,
        "done": 0,
        "current_group": 0,
        "results": [],
        "error": None,
        "error_code": None,
        "created_at": database.now_iso(),
        "finished_at": None,
        "stop_requested": False,
        "source_id": source_id,
        "source_record_id": source_record_id,
        "source_path": str(source_path),
        "mask_path": str(mask_path),
        "width": width,
        "height": height,
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "prompt_document_json": prompt_document_json,
        "masked_prompt": masked_prompt,
        "denoise": denoise,
        "seed": seed,
        "model": model,
        "loras": loras,
        "lora_strengths": lora_strengths,
        "steps": steps,
        "cfg": cfg,
        "grow": grow,
        "feather": feather,
        "comfy_source_name": comfy_source_name,
        "comfy_mask_name": comfy_mask_name,
        "lora_strength_model": config.DRAW_DEFAULT_LORA_STRENGTH_MODEL,
        "lora_strength_clip": config.DRAW_DEFAULT_LORA_STRENGTH_CLIP,
        "cancel_event": threading.Event(),
    }
    with inpaint.INPAINT_LOCK:
        if any(item.get("status") in {"queued", "running"} for item in inpaint.INPAINT_JOBS.values()):
            inpaint._cleanup_inpaint_inputs(job)
            raise HTTPException(status_code=409, detail="已有局部重绘任务在运行，请等待完成或先取消")
        inpaint.INPAINT_JOBS[job_id] = job
    try:
        task_registry.register("draw", job_id, total=count, resources=task_resources.for_kind("draw"))
    except database.ResourceConflictError as exc:
        inpaint.INPAINT_JOBS.pop(job_id, None)
        inpaint._cleanup_inpaint_inputs(job)
        raise HTTPException(status_code=409, detail=task_resources.conflict_message(exc)) from exc
    inpaint._persist_inpaint_job(job)
    threading.Thread(target=inpaint._run_inpaint_job, args=(job_id,), daemon=True).start()
    return {"job_id": job_id, "status": "queued", "created_at": job["created_at"]}


@router.get("/api/draw/inpaint/jobs/{job_id}")
def inpaint_job_status(job_id: str):
    job = inpaint.INPAINT_JOBS.get(job_id)
    if not job:
        job = database.get_batch_job(job_id)
        if not job or job.get("mode") != "inpaint":
            raise HTTPException(status_code=404, detail="局部重绘任务不存在")
        if job.get("status") == "running":
            job["status"] = "interrupted"
            job["error"] = "后端重启中断，任务无法继续"
            job["error_code"] = "INTERRUPTED"
    return inpaint._public_inpaint_job(job)


@router.post("/api/draw/inpaint/jobs/{job_id}/cancel")
def cancel_inpaint_job(job_id: str):
    job = inpaint.INPAINT_JOBS.get(job_id)
    if not job:
        job = database.get_batch_job(job_id)
        if not job or job.get("mode") != "inpaint":
            raise HTTPException(status_code=404, detail="局部重绘任务不存在")
    if job.get("status") in {"succeeded", "failed", "cancelled", "interrupted"}:
        return inpaint._public_inpaint_job(job)
    job["stop_requested"] = True
    job["status"] = "cancelled"
    job["error"] = "已手动停止"
    job["error_code"] = "CANCELLED"
    job["finished_at"] = database.now_iso()
    cancel_event = job.get("cancel_event")
    if cancel_event is not None:
        cancel_event.set()
    inpaint._persist_inpaint_job(job)
    # 运行中的内存任务由 worker 在当前候选结束后统一释放资源，避免
    # 取消响应先释放 GPU/ComfyUI 而当前 ComfyUI prompt 仍在执行。
    if job_id not in inpaint.INPAINT_JOBS:
        try:
            task_registry.finish("draw", job_id, "cancelled", job["error"])
        except Exception:
            pass
    return inpaint._public_inpaint_job(job)
