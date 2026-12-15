"""绘画模型与 LoRA 路由。"""

from __future__ import annotations

from pathlib import Path
from fastapi import HTTPException
import config
import database
import generation_specs
from comfy_worker import DEFAULT_MODEL, LORAS_DIR, list_diffusion_models, list_loras
from fastapi import APIRouter

router = APIRouter()


PROTECT_THRESHOLD = 50


TURBO_LORA_STEM = "anima-turbo-lora-v0.2"


def _ensure_turbo_lora(loras: list) -> list:
    """强制包含 anima-turbo LoRA。

    2026-11-06 用户确认：缺少 anima-turbo-lora-v0.2 时画面会发白、对比度低、
    角色特征不稳定；历史 7,616 条记录中 7,580 条都带了它。因此在所有生成入口
    统一注入，避免漏选。
    """
    names = [str(item) for item in loras if str(item).strip()]
    if any(TURBO_LORA_STEM in name for name in names):
        return names
    names.append(TURBO_LORA_STEM)
    return names


@router.get("/api/loras")
def get_loras() -> dict:
    """返回 ComfyUI LoRA 目录下的模型文件列表（含使用次数与保护状态）。"""
    counts = database.lora_usage_counts()
    items = []
    for item in list_loras():
        name = item["name"]
        usage = counts.get(name, 0)
        if usage >= PROTECT_THRESHOLD and not database.get_lora_protection(name):
            database.set_lora_protection(name, True)
        item["usage_count"] = usage
        item["protected"] = database.get_lora_protection(name)
        items.append(item)
    return {"loras": items}


@router.delete("/api/loras/{filename}")
def delete_lora(filename: str) -> dict:
    """删除 ComfyUI LoRA 目录下的指定 LoRA 文件。"""
    if not filename or Path(filename).name != filename or not filename.endswith(".safetensors"):
        raise HTTPException(status_code=400, detail="文件名不合法")
    path = LORAS_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="LoRA 文件不存在")
    if database.get_lora_protection(filename):
        raise HTTPException(status_code=403, detail="该 LoRA 已被保护，请先取消保护")
    path.unlink(missing_ok=True)
    return {"ok": True}


@router.post("/api/loras/{filename}/protect")
def protect_lora(filename: str) -> dict:
    """为指定 LoRA 添加保护标记。"""
    if not filename or Path(filename).name != filename or not filename.endswith(".safetensors"):
        raise HTTPException(status_code=400, detail="文件名不合法")
    if not (LORAS_DIR / filename).exists():
        raise HTTPException(status_code=404, detail="LoRA 文件不存在")
    database.set_lora_protection(filename, True)
    return {"ok": True, "protected": True}


@router.post("/api/loras/{filename}/unprotect")
def unprotect_lora(filename: str) -> dict:
    """取消指定 LoRA 的保护标记。"""
    if not filename or Path(filename).name != filename or not filename.endswith(".safetensors"):
        raise HTTPException(status_code=400, detail="文件名不合法")
    if not (LORAS_DIR / filename).exists():
        raise HTTPException(status_code=404, detail="LoRA 文件不存在")
    database.set_lora_protection(filename, False)
    return {"ok": True, "protected": False}


@router.get("/api/models")
def get_models() -> dict:
    """返回可选的绘画底模列表和默认底模。"""
    models = []
    for item in list_diffusion_models():
        models.append(
            {
                **item,
                **generation_specs.describe_model(
                    item["name"],
                    min_size=config.DRAW_WIDTH_MIN,
                    max_size=config.DRAW_WIDTH_MAX,
                ),
            }
        )
    profiles = [
        generation_specs.describe_profile(
            profile,
            min_size=config.DRAW_WIDTH_MIN,
            max_size=config.DRAW_WIDTH_MAX,
        )
        for profile in generation_specs.PROFILES.values()
    ]
    return {
        "models": models,
        "default": DEFAULT_MODEL,
        "default_generation": generation_specs.describe_model(
            DEFAULT_MODEL,
            min_size=config.DRAW_WIDTH_MIN,
            max_size=config.DRAW_WIDTH_MAX,
        ),
        "profiles": profiles,
        "aspect_ratios": [dict(item) for item in generation_specs.ASPECT_RATIOS],
    }
