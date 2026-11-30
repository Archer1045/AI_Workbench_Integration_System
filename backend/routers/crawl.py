"""Danbooru 训练集采集接口：预览、导入与断点记录。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

import config
import danbooru_crawler
from routers import train

router = APIRouter(prefix="/api/train/crawl", tags=["crawl"])


@router.get("/status")
def crawl_status() -> dict:
    """检查 Edge 调试端口与 Danbooru 标签页是否就绪。"""
    try:
        pages = danbooru_crawler.list_pages()
    except danbooru_crawler.CrawlError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    return {
        "ok": True,
        "page_count": len(pages),
        "danbooru_open": danbooru_crawler._danbooru_page() is not None,
    }


@router.post("/preview")
def crawl_preview(payload: dict) -> dict:
    """按标签搜索 Danbooru 帖子，返回预览列表与游标任务 ID。"""
    tags = str(payload.get("tags") or "").strip()
    if not tags:
        raise HTTPException(status_code=400, detail="请先填写要抓取的标签")
    try:
        limit = int(payload.get("limit") or 20)
        page = int(payload.get("page") or 1)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="数量或页码格式不正确") from None
    if not 1 <= limit <= 50:
        raise HTTPException(status_code=400, detail="单次预览数量必须在 1-50 之间")
    if not 1 <= page <= 100:
        raise HTTPException(status_code=400, detail="页码必须在 1-100 之间")
    try:
        posts = danbooru_crawler.search_posts(
            tags,
            limit=limit,
            page=page,
            score=str(payload.get("score") or ""),
            rating=str(payload.get("rating") or ""),
        )
    except danbooru_crawler.CrawlError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    task_id = danbooru_crawler.save_preview(tags, posts, page)
    return {"task_id": task_id, "count": len(posts), "posts": posts}


@router.post("/import")
def crawl_import(payload: dict) -> dict:
    """把预览里选中的帖子写入训练集目录。"""
    posts = payload.get("posts")
    if not isinstance(posts, list) or not posts:
        raise HTTPException(status_code=400, detail="没有可导入的帖子")
    if len(posts) > 50:
        raise HTTPException(status_code=400, detail="单次最多导入 50 张")
    with train.TRAIN_LOCK:
        if any(job["status"] == "running" for job in train.TRAIN_JOBS.values()):
            raise HTTPException(status_code=409, detail="训练进行中，先等训练结束再导入数据集")
    try:
        return danbooru_crawler.import_posts(posts, config.DATASET_DIR)
    except danbooru_crawler.CrawlError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.get("/tasks")
def crawl_tasks() -> dict:
    """列出最近的预览任务记录（断点游标）。"""
    return {"tasks": danbooru_crawler.list_tasks()}
