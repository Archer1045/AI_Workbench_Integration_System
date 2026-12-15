"""批量绘画路由与批次恢复。"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from fastapi import Body, HTTPException
import database
import task_registry
import task_resources
from fastapi import APIRouter
from drawing import base, guard, pipeline
from routers import draw_models

router = APIRouter()


@router.post("/api/draw/batch")
def draw_batch(payload: dict = Body(...)):
    """批量绘画：多组提示词，每组指定张数，后台执行并返回任务ID。"""
    model = base._validate_model(payload.get("model"))
    fallback_negative = str(payload.get("negative_prompt") or "")
    groups_raw = payload.get("groups")
    if not groups_raw:
        prompt = str(payload.get("prompt") or "").strip()
        raw_document = payload.get("prompt_document")
        if not prompt and not raw_document:
            raise HTTPException(status_code=400, detail="prompt 不能为空")
        groups_raw = [
            {
                "prompt": prompt,
                "prompt_document": raw_document,
                "count": int(payload.get("count", base.GROUP_COUNT_MIN)),
            }
        ]

    groups: list[dict] = []
    for group in groups_raw:
        raw_prompt = str(group.get("prompt") or "").strip()
        count = int(group.get("count", base.GROUP_COUNT_MIN))
        if count < base.GROUP_COUNT_MIN or count > base.MAX_GROUP_COUNT:
            raise HTTPException(
                status_code=400,
                detail=f"每组张数必须在 {base.GROUP_COUNT_MIN}-{base.MAX_GROUP_COUNT} 张之间",
            )
        prompt, group_negative, document_json = base._resolve_draw_document(
            raw_prompt,
            group.get("prompt_document"),
            fallback_negative,
        )
        character_regions = guard._normalize_character_regions(group.get("character_regions"))
        if character_regions:
            declared = base._expected_count(prompt)
            if declared is not None and declared != len(character_regions):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"分区数量 {len(character_regions)} 与提示词声明的人数 "
                        f"{declared} 不一致"
                    ),
                )
        groups.append(
            {
                "prompt": prompt,
                "negative_prompt": group_negative,
                "prompt_document_json": document_json,
                "count": count,
                "character_regions": character_regions,
            }
        )

    total = sum(group["count"] for group in groups)
    if total > base.MAX_TOTAL_COUNT:
        raise HTTPException(status_code=400, detail=f"总张数最多 {base.MAX_TOTAL_COUNT} 张")
    batch_loras = draw_models._ensure_turbo_lora(payload.get("loras") or [])
    base._validate_lora_compatibility(batch_loras)

    settings = base._parse_draw_settings(payload, model)
    generation_config = {
        "negative_prompt": fallback_negative,
        **settings,
        "model": model,
        "loras": batch_loras,
        "seed": payload.get("seed"),
    }

    job_id = uuid.uuid4().hex
    pass
    with pipeline.ACTIVE_BATCH_LOCK:
        if pipeline.ACTIVE_BATCH_ID and pipeline.BATCH_JOBS.get(pipeline.ACTIVE_BATCH_ID, {}).get("status") == "running":
            raise HTTPException(status_code=409, detail="已有绘画任务在运行，请等待完成或先停止")
    task_registry.register("draw", job_id, total=total, resources=task_resources.for_kind("draw"))
    with pipeline.ACTIVE_BATCH_LOCK:
        pipeline.ACTIVE_BATCH_ID = job_id
    pipeline.BATCH_JOBS[job_id] = {
        "batch_id": job_id,
        "status": "running",
        "total": total,
        "done": 0,
        "current_group": 0,
        "results": [],
        "error": None,
        "created_at": database.now_iso(),
        "finished_at": None,
        "stop_requested": False,
    }
    pipeline._persist_job(pipeline.BATCH_JOBS[job_id])
    threading.Thread(target=pipeline._run_batch, args=(job_id, groups, generation_config), daemon=True).start()
    return {"batch_id": job_id, "total": total, "status": "running"}


@router.get("/api/draw/batch/{batch_id}")
def draw_batch_status(batch_id: str) -> dict:
    """查询批量绘画任务进度。"""
    job = pipeline.BATCH_JOBS.get(batch_id)
    if not job:
        job = database.get_batch_job(batch_id)
    if not job:
        raise HTTPException(status_code=404, detail="batch not found")
    result = dict(job)
    try:
        started_at = datetime.fromisoformat(str(job.get("created_at") or ""))
        local_timezone = datetime.now().astimezone().tzinfo
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=local_timezone)
        finished_value = job.get("finished_at")
        ended_at = (
            datetime.fromisoformat(str(finished_value))
            if finished_value
            else datetime.now(started_at.tzinfo)
        )
        if ended_at.tzinfo is None:
            ended_at = ended_at.replace(tzinfo=started_at.tzinfo)
        result["elapsed_seconds"] = max(
            0,
            int((ended_at - started_at).total_seconds()),
        )
    except (TypeError, ValueError):
        result["elapsed_seconds"] = max(
            0,
            int(result.get("duration_seconds") or 0),
        )
    result["server_now"] = database.now_iso()
    return result


@router.post("/api/draw/batch/{batch_id}/stop")
def stop_batch(batch_id: str) -> dict:
    """请求停止批量绘画任务（当前图完成后停止）。"""
    job = pipeline.BATCH_JOBS.get(batch_id)
    if not job:
        job = database.get_batch_job(batch_id)
    if not job:
        raise HTTPException(status_code=404, detail="batch not found")
    job["stop_requested"] = True
    pipeline._persist_job(job)
    return {"ok": True}


def restore_batch_jobs() -> None:
    """后端启动时把运行中的批量任务标记为中断。"""
    for job in database.list_batch_jobs():
        if job.get("status") == "running":
            job["status"] = "interrupted"
            job["error"] = "后端重启中断，任务无法继续"
            job["finished_at"] = database.now_iso()
            database.save_batch_job(job)
