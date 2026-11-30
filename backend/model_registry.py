"""模型槽位自动识别。

识别顺序（按优先级）：
1. 目录槽位：diffusion_models / text_encoders / vae
2. safetensors 张量结构：只读文件头，不加载权重
3. 元数据：ss_base_model_version / modelspec.architecture，只作辅助
4. 文件名：只作展示和最后的提示，不作为识别依据

认不出的架构一律返回 unknown，由调用方要求用户确认，不静默开训。
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from pathlib import Path

import config

HEADER_MAX_BYTES = 100 * 1024 * 1024

KIND_ANIMA = "anima"
KIND_QWEN_TEXT_ENCODER = "qwen_text_encoder"
KIND_VAE = "vae"
KIND_UNKNOWN = "unknown"

SLOT_BASE = "base"
SLOT_TEXT_ENCODER = "text_encoder"
SLOT_VAE = "vae"

KIND_TO_SLOT = {
    KIND_ANIMA: SLOT_BASE,
    KIND_QWEN_TEXT_ENCODER: SLOT_TEXT_ENCODER,
    KIND_VAE: SLOT_VAE,
}

SLOT_TO_KIND = {
    SLOT_BASE: KIND_ANIMA,
    SLOT_TEXT_ENCODER: KIND_QWEN_TEXT_ENCODER,
    SLOT_VAE: KIND_VAE,
}

SLOT_LABELS = {
    SLOT_BASE: "底模",
    SLOT_TEXT_ENCODER: "文本编码器",
    SLOT_VAE: "VAE",
}

ANIMA_PREFIXES = (
    "model.diffusion_model.llm_adapter.",
    "model.diffusion_model.x_embedder.proj.",
)


@dataclass(frozen=True)
class ModelEntry:
    path: str
    name: str
    size: int
    mtime: float
    slot: str
    kind: str
    reason: str
    is_net: bool


def read_safetensors_header(path: Path) -> dict:
    """只读 safetensors 文件头，返回张量名到描述的映射。"""
    with path.open("rb") as handle:
        raw_len = handle.read(8)
        if len(raw_len) != 8:
            raise ValueError(f"不是有效的 safetensors 文件（头长度不足）：{path}")
        header_len = struct.unpack("<Q", raw_len)[0]
        if header_len <= 0 or header_len > HEADER_MAX_BYTES:
            raise ValueError(f"safetensors 头长度异常（{header_len} 字节）：{path}")
        raw = handle.read(header_len)
    if len(raw) != header_len:
        raise ValueError(f"safetensors 头不完整：{path}")
    header = json.loads(raw.decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError(f"safetensors 头不是 JSON 对象：{path}")
    return header


def detect_kind(
    header: dict, expected_slot: str = "", path: Path | None = None
) -> tuple[str, str]:
    """按张量结构判断模型类型，返回 (kind, 依据说明)。"""
    keys = [key for key in header if key != "__metadata__"]
    metadata = header.get("__metadata__") or {}
    if not isinstance(metadata, dict):
        metadata = {}

    # Anima 训练用转换版：net.* 前缀（anima_train_network 要求底模是这种格式）。
    # 仅凭 net.* 前缀判断，误判风险由训练入口的 _is_net_format 再校验。
    if any(key.startswith("net.") for key in keys):
        return KIND_ANIMA, "张量含 net.* 前缀（Anima 训练用转换版）"

    for prefix in ANIMA_PREFIXES:
        if any(key.startswith(prefix) for key in keys):
            return KIND_ANIMA, f"张量含 {prefix}*（Anima 底模结构）"

    has_embed = "model.embed_tokens.weight" in keys
    has_layers = any(key.startswith("model.layers.") for key in keys)
    if has_embed and has_layers:
        return (
            KIND_QWEN_TEXT_ENCODER,
            "张量含 model.embed_tokens.weight 与 model.layers.*（Qwen 文本编码器结构）",
        )

    has_encoder = any(key.startswith("encoder.") for key in keys)
    has_decoder = any(key.startswith("decoder.") for key in keys)
    if has_encoder and has_decoder:
        return KIND_VAE, "张量含 encoder.* 与 decoder.*（VAE 结构）"

    arch = str(metadata.get("modelspec.architecture") or "").strip()
    base_version = str(metadata.get("ss_base_model_version") or "").strip()
    if arch or base_version:
        hint = arch or base_version
        return KIND_UNKNOWN, f"元数据提示 {hint}，但张量结构未匹配已知架构，需人工确认"

    suffix = f"（文件 {path.name}）" if path is not None else ""
    return KIND_UNKNOWN, f"张量结构未匹配已知架构{suffix}，需人工确认"


def _model_roots() -> list[tuple[Path, str]]:
    return [
        (config.MODELS_DIR, SLOT_BASE),
        (config.TEXT_ENCODERS_DIR, SLOT_TEXT_ENCODER),
        (config.VAE_DIR, SLOT_VAE),
    ]


def _load_cache() -> dict:
    """读取派生缓存；文件不存在或损坏时按空缓存处理，下次扫描重建。"""
    try:
        raw = config.MODEL_SCAN_CACHE.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def _save_cache(entries: dict) -> None:
    config.MODEL_SCAN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    config.MODEL_SCAN_CACHE.write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def scan_models(roots: list[tuple[Path, str]] | None = None) -> list[ModelEntry]:
    """扫描模型目录，返回全部 safetensors 的识别结果（按大小和修改时间缓存）。"""
    cache = _load_cache()
    changed = False
    entries: list[ModelEntry] = []
    for root, slot in roots or _model_roots():
        if not root.exists():
            continue
        for path in sorted(root.glob("*.safetensors")):
            try:
                stat = path.stat()
            except OSError:
                continue
            key = str(path)
            cached = cache.get(key)
            kind = None
            reason = ""
            is_net = False
            if (
                isinstance(cached, dict)
                and cached.get("size") == stat.st_size
                and cached.get("mtime") == stat.st_mtime
                and cached.get("slot") == slot
            ):
                kind = cached.get("kind")
                reason = str(cached.get("reason") or "")
                is_net = bool(cached.get("is_net"))
            if kind is None:
                header = read_safetensors_header(path)
                kind, reason = detect_kind(header, expected_slot=slot, path=path)
                is_net = any(
                    tensor.startswith("net.")
                    for tensor in header
                    if tensor != "__metadata__"
                )
                cache[key] = {
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "slot": slot,
                    "kind": kind,
                    "reason": reason,
                    "is_net": is_net,
                }
                changed = True
            entries.append(
                ModelEntry(
                    path=str(path),
                    name=path.name,
                    size=stat.st_size,
                    mtime=stat.st_mtime,
                    slot=slot,
                    kind=kind,
                    reason=reason,
                    is_net=is_net,
                )
            )
    if changed:
        _save_cache(cache)
    return entries


def _base_rank(entry: ModelEntry) -> tuple:
    """底模排序：原版优先于 net 转换版，其次修改时间新的优先。"""
    return (1 if entry.is_net else 0, -entry.mtime)


def _name_rank(entry: ModelEntry, preferred: str) -> tuple:
    """文本编码器 / VAE 排序：与配置同名的优先，其次修改时间新的优先。"""
    return (0 if entry.name == preferred else 1, -entry.mtime)


def pick_default(kind: str, entries: list[ModelEntry] | None = None) -> Path | None:
    """按类型挑默认文件。"""
    entries = scan_models() if entries is None else entries
    candidates = [entry for entry in entries if entry.kind == kind]
    if not candidates:
        return None
    if kind == KIND_ANIMA:
        candidates.sort(key=_base_rank)
    elif kind == KIND_QWEN_TEXT_ENCODER:
        candidates.sort(key=lambda entry: _name_rank(entry, config.CLIP_NAME))
    elif kind == KIND_VAE:
        candidates.sort(key=lambda entry: _name_rank(entry, config.VAE_NAME))
    else:
        return None
    return Path(candidates[0].path)


def resolve_slot(slot: str) -> Path:
    """解析槽位的默认文件：环境变量覆盖优先，其次按张量结构识别。"""
    if slot == SLOT_TEXT_ENCODER:
        if config.QWEN3_PATH.exists():
            return config.QWEN3_PATH
        path = pick_default(KIND_QWEN_TEXT_ENCODER)
    elif slot == SLOT_VAE:
        if config.VAE_PATH.exists():
            return config.VAE_PATH
        path = pick_default(KIND_VAE)
    elif slot == SLOT_BASE:
        path = pick_default(KIND_ANIMA)
    else:
        raise ValueError(f"未知模型槽位：{slot}")
    if path is None:
        raise FileNotFoundError(f"没有识别到可用的{SLOT_LABELS.get(slot, slot)}文件")
    return path


def slot_summary(entries: list[ModelEntry] | None = None) -> dict:
    """汇总三个槽位的默认值与候选，供前端展示识别结果。"""
    entries = scan_models() if entries is None else entries
    slots: dict[str, dict] = {}
    for slot, kind in SLOT_TO_KIND.items():
        candidates = [entry for entry in entries if entry.slot == slot]
        default = pick_default(kind, candidates)
        slots[slot] = {
            "label": SLOT_LABELS[slot],
            "default": str(default) if default is not None else None,
            "candidates": [
                {
                    "path": entry.path,
                    "name": entry.name,
                    "kind": entry.kind,
                    "reason": entry.reason,
                    "size": entry.size,
                    "is_net": entry.is_net,
                    "usable": entry.kind == kind,
                }
                for entry in candidates
            ],
        }
    return {
        "slots": slots,
        "entries": [
            {
                "path": entry.path,
                "name": entry.name,
                "slot": entry.slot,
                "kind": entry.kind,
                "reason": entry.reason,
                "size": entry.size,
                "is_net": entry.is_net,
            }
            for entry in entries
        ],
    }
