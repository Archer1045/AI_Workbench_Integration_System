"""绘画路由兼容门面：按原顺序挂载拆出的子路由，并 re-export 原模块符号。"""
from __future__ import annotations

import base64
import io
import json
import random
import re
import requests
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from PIL import Image, ImageDraw, ImageFilter, ImageOps, UnidentifiedImageError
import content_filter
import config
import database
import generation_specs
import prompt_document
import task_state
import task_registry
import task_resources
from comfy_worker import DEFAULT_MODEL, LORAS_DIR, GenerationCancelled, _read_safetensors_header, classify_lora_purpose, generate, generate_img2img, generate_inpaint, list_diffusion_models, list_loras
from routers.chat import translate_text
from routers.settings_router import content_restriction_enabled, people_guard_enabled, visual_review_enabled

from . import draw_models as _draw_models_router
from . import image_library as _image_library_router
from . import draw_batch as _draw_batch_router
from . import draw_role as _draw_role_router
from . import draw_inpaint as _draw_inpaint_router

from drawing.base import (
    AI_PRODUCT_DIR,
    COUNTER_IMAGE_JPEG_QUALITY,
    COUNTER_IMAGE_MAX_SIDE,
    DE_MOSAIC_TAGS,
    GROUP_COUNT_MIN,
    GROUP_NEGATIVE_TAGS,
    GROUP_POSE_MARKERS,
    MAX_GENERATE_RETRIES,
    MAX_GROUP_CANDIDATES,
    MAX_GROUP_COUNT,
    MAX_PEOPLE_GUARD_RETRIES,
    MAX_TOTAL_COUNT,
    OLLAMA_BASE,
    PEOPLE_GUARD_MIN_COUNT,
    VLM_COUNT_CONFIDENCE_KEY,
    VLM_COUNT_MODEL,
    VLM_MODEL,
    _classify_error,
    _expected_count,
    _expected_gender_counts,
    _generate_with_error_retries,
    _is_group_pose_prompt,
    _new_retry_seed,
    _parse_draw_settings,
    _parse_float_param,
    _parse_int_param,
    _parse_lora_strengths,
    _parse_region_mode,
    _parse_steps,
    _prepare_prompts,
    _resolve_draw_document,
    _review_quality_score,
    _validate_lora_compatibility,
    _validate_model,
)

from drawing.review import (
    _call_ollama_json,
    _counter_head_census_valid,
    _counter_prompt,
    _encode_counter_image,
    _encode_counter_image_object,
    _encode_region_images,
    _extract_json_object,
    _head_census_valid,
    _independent_count,
    _independent_count_once,
    _json_bool,
    _maybe_visual_review,
    _review_counts,
    _review_gender_counts,
    _review_image,
)

from drawing.guard import (
    COLLAGE_NEGATIVE_TAGS,
    _MULTI_VIEW_MARKERS,
    _discard_rejected_image,
    _generate_with_people_guard,
    _group_candidate_score,
    _group_pose_mismatch,
    _guard_failure_reason,
    _is_multi_view_prompt,
    _multiple_same_mismatch,
    _normalize_character_regions,
    _people_count_mismatch,
    _pick_best_group_candidate,
    _strengthen_negative_prompt,
    _strengthen_people_prompt,
)

from drawing.pipeline import (
    ACTIVE_BATCH_ID,
    ACTIVE_BATCH_LOCK,
    BATCH_JOBS,
    BATCH_LOCK,
    ROLE_DRAW_CANCELS,
    ROLE_DRAW_LOCK,
    ROLE_REQUEST_ID_RE,
    _generate_and_record,
    _persist_job,
    _role_pipeline_mask_png,
    _role_position_labels,
    _run_batch,
    _run_role_pipeline,
)

from drawing.inpaint import (
    INPAINT_JOBS,
    INPAINT_LOCK,
    INPAINT_MASK_DIR,
    INPAINT_MAX_MASK_BASE64,
    INPAINT_MAX_SIDE,
    INPAINT_MAX_SOURCE_BYTES,
    INPAINT_MIN_SIDE,
    INPAINT_SOURCE_DIR,
    INPAINT_SOURCE_RE,
    _cleanup_inpaint_inputs,
    _create_inpaint_source,
    _decode_inpaint_mask,
    _inpaint_source_meta_path,
    _inpaint_source_path,
    _normalize_inpaint_source,
    _persist_inpaint_job,
    _public_inpaint_job,
    _read_inpaint_source_meta,
    _resolve_inpaint_source,
    _run_inpaint_job,
    _validate_inpaint_text,
)

from routers.draw_models import (
    PROTECT_THRESHOLD,
    TURBO_LORA_STEM,
    _ensure_turbo_lora,
    delete_lora,
    get_loras,
    get_models,
    protect_lora,
    unprotect_lora,
)

from routers.image_library import (
    delete_image,
    export_images,
    get_image,
    get_test_image,
    image_library,
    image_library_batches,
    open_image_library,
)

from routers.draw_batch import (
    draw_batch,
    draw_batch_status,
    restore_batch_jobs,
    stop_batch,
)

from routers.draw_role import (
    cancel_role_draw,
    draw,
)

from routers.draw_inpaint import (
    cancel_inpaint_job,
    create_img2img,
    create_inpaint_job,
    inpaint_job_status,
    inpaint_source_preview,
    upload_inpaint_source,
)

router = APIRouter()
for _child in (_draw_models_router, _image_library_router, _draw_batch_router, _draw_role_router, _draw_inpaint_router):
    router.include_router(_child.router)
