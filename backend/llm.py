"""Ollama chat helper."""
from __future__ import annotations

import base64
import json

import requests

import config

OLLAMA_BASE = config.OLLAMA_BASE
MODEL = config.LOCAL_CHAT_MODEL

# 是否改走 DeepSeek：文本环节走 deepseek-chat，看图走 deepseek-flash。
CLOUD_ENABLED = False


def cloud_ready() -> bool:
    return bool(config.DEEPSEEK_API_KEY)


def cloud_status() -> dict:
    return {
        "enabled": CLOUD_ENABLED,
        "configured": cloud_ready(),
        "base_url": config.DEEPSEEK_BASE_URL,
        "model": config.DEEPSEEK_MODEL,
        "local_model": MODEL,
    }


def set_cloud_enabled(enabled: bool) -> dict:
    global CLOUD_ENABLED
    CLOUD_ENABLED = bool(enabled) and cloud_ready()
    return cloud_status()


def is_available() -> bool:
    try:
        return requests.get(OLLAMA_BASE, timeout=2).status_code == 200
    except Exception:
        return False


def chat(
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int = 800,
    timeout: int = 120,
    think: bool = True,
    model: str | None = None,
) -> str:
    use_model = model or MODEL
    if CLOUD_ENABLED and cloud_ready():
        return cloud_chat(
            messages,
            config.DEEPSEEK_BASE_URL,
            config.DEEPSEEK_API_KEY,
            config.DEEPSEEK_MODEL,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
        )
    if not think:
        response = requests.post(
            OLLAMA_BASE + "/api/chat",
            json={
                "model": use_model,
                "messages": messages,
                "stream": False,
                "think": False,
                "options": {"num_predict": max_tokens, "temperature": temperature},
            },
            timeout=timeout,
        )
        response.raise_for_status()
        return (response.json().get("message") or {}).get("content") or ""
    response = requests.post(
        OLLAMA_BASE + "/v1/chat/completions",
        json={
            "model": use_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"] or ""


def stream_chat(
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int = 1200,
    timeout: int = 300,
    think: bool = True,
):
    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
        "options": {"num_predict": max_tokens},
    }
    if not think:
        payload["think"] = False
    response = requests.post(
        OLLAMA_BASE + "/api/chat",
        json=payload,
        timeout=timeout,
        stream=True,
    )
    response.raise_for_status()
    for line in response.iter_lines(decode_unicode=True):
        if not line:
            continue
        try:
            data = json.loads(line)
        except Exception:
            continue
        message = data.get("message", {})
        reasoning = message.get("reasoning_content") or message.get("thinking") or ""
        content = message.get("content") or ""
        if reasoning:
            yield "thinking", reasoning
        if content:
            yield "answer", content
        if data.get("done"):
            break


def cloud_chat(
    messages: list[dict],
    base_url: str,
    api_key: str,
    model: str,
    temperature: float = 0.7,
    max_tokens: int = 800,
    timeout: int = 120,
) -> str:
    """调用 OpenAI 兼容的云端聊天接口（非流式）。"""
    if not base_url or not api_key or not model:
        raise ValueError("云端模型未配置（base_url/api_key/model 不能为空）")
    url = base_url.rstrip("/") + "/chat/completions"
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    # 云端在内容被截断或触发安全策略时可能返回 content: null，统一成空串交给上层重试。
    return (data["choices"][0]["message"]["content"] or "").strip()


def _image_mime(image_bytes: bytes) -> str:
    if image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if image_bytes[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def cloud_vision_chat(
    image_bytes: bytes,
    prompt_text: str,
    model: str = "",
    max_tokens: int = 3000,
    timeout: int = 180,
) -> str:
    """用 DeepSeek 多模态接口读图，要求结构化 JSON 输出并关闭思考。"""
    if not config.DEEPSEEK_API_KEY:
        raise ValueError("云端视觉模型未配置（DEEPSEEK_API_KEY 为空）")
    base_url = config.DEEPSEEK_BASE_URL
    if not base_url:
        raise ValueError("云端视觉模型未配置（base_url 为空）")
    encoded = base64.b64encode(image_bytes).decode("ascii")
    mime = _image_mime(image_bytes)
    response = requests.post(
        base_url.rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"},
        json={
            "model": model or config.DEEPSEEK_VISION_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime};base64,{encoded}",
                                "detail": "high",
                            },
                        },
                    ],
                }
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "stream": False,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    return (data["choices"][0]["message"]["content"] or "").strip()


def cloud_stream_chat(
    messages: list[dict],
    base_url: str,
    api_key: str,
    model: str,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    timeout: int = 300,
):
    """调用 OpenAI 兼容的云端聊天接口（流式），逐段返回 answer。"""
    if not base_url or not api_key or not model:
        raise ValueError("云端模型未配置（base_url/api_key/model 不能为空）")
    url = base_url.rstrip("/") + "/chat/completions"
    response = requests.post(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        },
        timeout=timeout,
        stream=True,
    )
    response.raise_for_status()
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            data = json.loads(payload)
        except Exception:
            continue
        choices = data.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        content = delta.get("content") or ""
        if content:
            yield "answer", content
