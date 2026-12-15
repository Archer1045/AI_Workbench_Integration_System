"""单图绘画与角色停止路由。"""

from __future__ import annotations

import threading
from fastapi import Body, HTTPException
import task_registry
import task_resources
from fastapi import APIRouter
from drawing import base, guard, pipeline
from routers import draw_models

router = APIRouter()


@router.post("/api/draw")
def draw(payload: dict = Body(...)):
    """兼容旧接口：单张绘画，同步返回结果。"""
    model = base._validate_model(payload.get("model"))
    prompt, negative_prompt, prompt_document_json = base._resolve_draw_document(
        str(payload.get("prompt") or ""),
        payload.get("prompt_document"),
        str(payload.get("negative_prompt") or ""),
    )
    single_loras = draw_models._ensure_turbo_lora(payload.get("loras") or [])
    base._validate_lora_compatibility(single_loras)
    settings = base._parse_draw_settings(payload, model)
    role_regions = guard._normalize_character_regions(payload.get("character_regions"))
    request_id = str(payload.get("request_id") or "").strip()
    role_cancel: threading.Event | None = None
    if request_id and pipeline.ROLE_REQUEST_ID_RE.match(request_id):
        role_cancel = threading.Event()
        with pipeline.ROLE_DRAW_LOCK:
            pipeline.ROLE_DRAW_CANCELS[request_id] = role_cancel
    try:
        if payload.get("role_mode") and role_regions and len(role_regions) >= 2:
            raw_seed = payload.get("seed")
            try:
                seed_value = int(raw_seed) if raw_seed not in (None, "") else None
            except (TypeError, ValueError):
                seed_value = None
            return pipeline._run_role_pipeline(
                prompt,
                negative_prompt,
                prompt_document_json,
                model,
                single_loras,
                settings,
                role_regions,
                seed_value,
                cancel_event=role_cancel,
            )
        with task_registry.resource_scope(
            "draw",
            task_resources.for_kind("draw"),
            payload={"mode": "single"},
        ):
            result = pipeline._generate_and_record(
                prompt,
                negative_prompt,
                settings["width"],
                settings["height"],
                settings["steps"],
                settings["cfg"],
                model,
                single_loras,
                payload.get("seed"),
                None,
                0,
                0,
                settings["lora_strength_model"],
                settings["lora_strength_clip"],
                settings["lora_strengths"],
                prompt_document_json=prompt_document_json,
                character_regions=guard._normalize_character_regions(payload.get("character_regions")),
                region_base_strength=settings["region_base_strength"],
                region_mode=settings["region_mode"],
                cancel_event=role_cancel,
            )
        return result
    finally:
        if request_id:
            with pipeline.ROLE_DRAW_LOCK:
                pipeline.ROLE_DRAW_CANCELS.pop(request_id, None)


@router.post("/api/draw/cancel/{request_id}")
def cancel_role_draw(request_id: str):
    """停止角色模式串行生成：置位取消标记，后端在当前步骤后中断。"""
    with pipeline.ROLE_DRAW_LOCK:
        event = pipeline.ROLE_DRAW_CANCELS.get(request_id)
    if event is None:
        raise HTTPException(status_code=404, detail="没有正在运行的任务")
    event.set()
    return {"ok": True, "request_id": request_id}
