"""Blender 渲染接口：角色注册、渲染任务与产物图片。"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

import blender_render
import database

router = APIRouter(prefix="/api/blender", tags=["blender"])


@router.get("/characters")
def list_characters() -> dict:
    """返回已注册的角色，并把 characters.json 的旧记录补进资产库。"""
    blender_render.sync_characters_to_db()
    return {"characters": blender_render.load_characters()}


@router.get("/characters/{character_id}/assets")
def list_character_assets(character_id: str) -> dict:
    """返回角色在资产库中的 VRM/PMX 等多版本资产。"""
    if blender_render.get_character(character_id) is None:
        raise HTTPException(status_code=404, detail="角色不存在")
    return {"character_id": character_id, "assets": database.list_character_assets(character_id)}


@router.post("/characters")
def create_character(payload: dict) -> dict:
    """注册角色：name 必填，vrm_path 建议一并传。"""
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="请填写角色名称")
    character = blender_render.register_character(
        name=name,
        work=str(payload.get("work") or ""),
        vrm_path=str(payload.get("vrm_path") or ""),
        note=str(payload.get("note") or ""),
    )
    return character


@router.post("/render")
def create_render_job(payload: dict) -> dict:
    """创建 Blender 渲染任务；GPU 被占用时由全局 handler 返回 409。"""
    try:
        manifest = blender_render.start_render(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return manifest


@router.get("/jobs/{job_id}")
def get_render_job(job_id: str) -> dict:
    """读取渲染任务的 manifest。"""
    manifest = blender_render.load_manifest(job_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="渲染任务不存在")
    return manifest


@router.get("/jobs/{job_id}/images/{filename}")
def get_render_image(job_id: str, filename: str) -> FileResponse:
    """返回渲染产物图片。"""
    path = blender_render.job_dir(job_id) / "images" / Path(filename).name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="图片不存在")
    return FileResponse(str(path), media_type="image/png")
