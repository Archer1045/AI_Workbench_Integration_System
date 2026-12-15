"""图片库与图片文件路由。"""

from __future__ import annotations

import io
import subprocess
import zipfile
from pathlib import Path
from fastapi import Body, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
import config
import database
from fastapi import APIRouter
from drawing import base

router = APIRouter()


@router.get("/api/images/library")
def image_library(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    model: str | None = Query(None),
    status: str | None = Query(None),
    keyword: str | None = Query(None),
    batch_id: str | None = Query(None),
    page: int = Query(
        config.QUERY_IMAGE_LIBRARY_PAGE_DEFAULT,
        ge=config.QUERY_PAGE_MIN,
    ),
    page_size: int = Query(
        config.QUERY_IMAGE_LIBRARY_PAGE_SIZE_DEFAULT,
        ge=config.QUERY_PAGE_MIN,
        le=config.QUERY_IMAGE_LIBRARY_PAGE_SIZE_MAX,
    ),
) -> dict:
    """分页查询图片库。"""
    return database.query_draw_images(
        date_from,
        date_to,
        model,
        status,
        keyword,
        batch_id,
        page,
        page_size,
    )


@router.get("/api/images/library/batches")
def image_library_batches(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    model: str | None = Query(None),
    status: str | None = Query(None),
    keyword: str | None = Query(None),
) -> dict:
    """图片库按批次分组统计。"""
    return {"items": database.list_draw_batches(date_from, date_to, model, status, keyword)}


@router.post("/api/images/library/export")
def export_images(payload: dict = Body(...)) -> StreamingResponse:
    """按记录 ID 批量导出图片为 zip。"""
    ids = [int(item) for item in (payload.get("ids") or []) if str(item).isdigit()]
    if not ids:
        raise HTTPException(status_code=400, detail="请选择要导出的图片")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for record_id in ids:
            record = database.get_draw_image(record_id)
            if not record or not record.get("image_path"):
                continue
            path = Path(record["image_path"])
            if path.exists():
                archive.write(path, arcname=path.name)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="image-library.zip"'},
    )


@router.delete("/api/images/library/{record_id}")
def delete_image(record_id: int) -> dict:
    """删除图片库记录并尝试删除对应文件。"""
    record = database.get_draw_image(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="记录不存在")
    image_path = record.get("image_path")
    if image_path:
        try:
            Path(image_path).unlink(missing_ok=True)
        except OSError:
            pass
    database.delete_draw_image(record_id)
    return {"ok": True}


@router.get("/api/images/{filename}")
def get_image(filename: str) -> Response:
    """从 AIproduct 目录提供生成的图片。"""
    safe_name = Path(filename).name
    path = base.AI_PRODUCT_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="image not found")
    return Response(path.read_bytes(), media_type="image/png")


@router.get("/api/test-images/{filename}")
def get_test_image(filename: str) -> Response:
    """从对比出图目录提供测试图片。"""
    safe_name = Path(filename).name
    path = config.COMPARE_OUTPUT_DIR / safe_name
    if not path.exists():
        raise HTTPException(status_code=404, detail="image not found")
    return Response(path.read_bytes(), media_type="image/png")


@router.post("/api/images/open-library")
def open_image_library() -> dict:
    """在资源管理器中打开 AIproduct 图片目录。"""
    base.AI_PRODUCT_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(["explorer.exe", str(base.AI_PRODUCT_DIR)])
    return {"ok": True, "path": str(base.AI_PRODUCT_DIR)}
