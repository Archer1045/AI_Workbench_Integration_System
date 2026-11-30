"""把 Blender 渲染图导入 LoRA 训练集，并按批记录以便整批撤出。

对应规划（记录/绘画-建模-动画串联规划-20261127.md）的 P3：
- 渲染图与 2D 数据集混用，按「有效训练曝光占比」控制比例；
- 每批导入记 manifest（dataset_batch_id），可整批撤出；
- captions 显式标注 3d/render，避免把渲染痕迹学进角色特征。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import config

BATCHES_PATH = Path(config.BLENDER_JOBS_DIR).parent / "render_imports.json"
DEFAULT_CAPTION_PREFIX = "3d, render"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _load_batches() -> list[dict]:
    path = Path(BATCHES_PATH)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return list(data.get("batches") or [])


def _save_batches(batches: list[dict]) -> None:
    path = Path(BATCHES_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"batches": batches}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _dataset_dir() -> Path:
    path = Path(config.DATASET_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _render_images(job_id: str, image_names: list[str] | None) -> list[Path]:
    images_dir = Path(config.BLENDER_JOBS_DIR) / job_id / "images"
    if not images_dir.is_dir():
        raise ValueError("渲染任务没有图片目录")
    files = sorted(
        p for p in images_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )
    if not files:
        raise ValueError("渲染任务没有图片")
    if not image_names:
        return files
    wanted = {name.strip() for name in image_names if name.strip()}
    picked = [p for p in files if p.name in wanted]
    if not picked:
        raise ValueError("指定的图片在渲染任务里不存在")
    return picked


def import_render_images(
    job_id: str,
    image_names: list[str] | None = None,
    caption_tags: list[str] | None = None,
    batch_id: str = "",
    dry_run: bool = False,
) -> dict:
    """把渲染图复制进训练集并生成 caption，返回本次批次清单。"""
    source_files = _render_images(job_id, image_names)
    dataset_dir = _dataset_dir()
    tags = [str(tag).strip() for tag in (caption_tags or []) if str(tag).strip()]
    if not tags:
        tags = DEFAULT_CAPTION_PREFIX.split(", ")
    elif not any(tag in {"3d", "render"} for tag in tags):
        tags = [DEFAULT_CAPTION_PREFIX, *tags]
    caption = ", ".join(tags)

    resolved_batch = batch_id.strip() or f"render-{job_id[:8]}-{int(time.time())}"
    planned = []
    for index, source in enumerate(source_files):
        target_name = f"render_{job_id[:8]}_{index:03d}{source.suffix.lower()}"
        target = dataset_dir / target_name
        planned.append((source, target))

    if not dry_run:
        for source, target in planned:
            shutil.copy2(source, target)
            target.with_suffix(".txt").write_text(caption, encoding="utf-8")
        batches = _load_batches()
        batches.append(
            {
                "batch_id": resolved_batch,
                "job_id": job_id,
                "caption": caption,
                "files": [target.name for _, target in planned],
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        _save_batches(batches)

    return {
        "batch_id": resolved_batch,
        "job_id": job_id,
        "caption": caption,
        "count": len(planned),
        "files": [target.name for _, target in planned],
        "dry_run": dry_run,
    }


def rollback_batch(batch_id: str) -> dict:
    """撤出一批渲染图（删图与 caption，仅限本模块导入的文件）。"""
    batches = _load_batches()
    entry = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if entry is None:
        raise ValueError("批次不存在")
    dataset_dir = _dataset_dir()
    removed = []
    for name in entry.get("files") or []:
        image = dataset_dir / Path(name).name
        caption = image.with_suffix(".txt")
        for path in (image, caption):
            if path.is_file():
                path.unlink()
                removed.append(path.name)
    batches = [item for item in batches if item.get("batch_id") != batch_id]
    _save_batches(batches)
    return {"batch_id": batch_id, "removed": removed, "count": len(removed)}


def dataset_ratio(repeats: int = 1) -> dict:
    """估算训练集里 3D 渲染图的有效训练曝光占比。"""
    dataset_dir = _dataset_dir()
    images = [
        p
        for p in dataset_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    ]
    render = [p for p in images if p.name.startswith("render_")]
    total = len(images)
    ratio = (len(render) * repeats) / (total * repeats) if total else 0.0
    return {
        "image_count": total,
        "render_count": len(render),
        "ratio": round(ratio, 4),
        "ratio_percent": round(ratio * 100, 2),
    }


def list_batches() -> list[dict]:
    return _load_batches()
