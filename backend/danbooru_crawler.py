"""Danbooru 训练集采集。

后端直连 danbooru.donmai.us 会被 Cloudflare 拦截（403 或 SSL 错误），所以所有请求都
通过 Edge 的 CDP 在页面内执行 fetch，带浏览器自己的 cookie 与 clearance。抓到的图片与
标签直接写入训练集目录，标签取自 Danbooru 自带的 tag_string 字段。
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import requests
import websocket

import config

# 写入 .txt 时排除的元数据标签（评论、翻译、水印、版权声明等）
META_TAG_BLACKLIST = {
    "chinese_commentary",
    "commentary",
    "commentary_request",
    "translated",
    "translation_request",
    "translated_commentary",
    "english_commentary",
    "japanese_commentary",
    "korean_commentary",
    "watermark",
    "signature",
    "artist_name",
    "web_address",
    "twitter_username",
    "patreon_username",
    "commission",
    "highres",
    "absurdres",
    "incredibly_absurdres",
    "lowres",
    "bad_id",
    "bad_pixiv_id",
    "bad_twitter_id",
    "bad_link",
}

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


class CrawlError(RuntimeError):
    """抓图链路上的可解释错误。"""


def list_pages() -> list[dict]:
    """列出 Edge 当前可调试的页面 target。"""
    try:
        response = requests.get(f"{config.EDGE_CDP_ENDPOINT}/json/list", timeout=10)
        response.raise_for_status()
        targets = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise CrawlError(f"连接 Edge 调试端口失败：{exc}") from exc
    if not isinstance(targets, list):
        raise CrawlError("Edge 调试端口返回了异常数据")
    return [target for target in targets if target.get("type") == "page"]


def _danbooru_page() -> dict | None:
    for page in list_pages():
        if config.DANBOORU_ORIGIN in (page.get("url") or ""):
            return page
    return None


def _open_tab(url: str) -> dict:
    try:
        response = requests.put(
            f"{config.EDGE_CDP_ENDPOINT}/json/new?{quote(url, safe='')}", timeout=15
        )
        response.raise_for_status()
        target = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise CrawlError(f"打开 Danbooru 标签页失败：{exc}") from exc
    if not isinstance(target, dict):
        raise CrawlError("Edge 没有返回新标签页信息")
    return target


def _close_tab(target: dict) -> None:
    """关闭采集时临时打开的标签页，避免堆一堆标签。"""
    target_id = str(target.get("id") or "")
    if not target_id:
        return
    try:
        requests.get(f"{config.EDGE_CDP_ENDPOINT}/json/close/{target_id}", timeout=10)
    except requests.RequestException:
        pass


class CdpPage:
    """最小 CDP 页面客户端，只用到 Runtime.evaluate。"""

    def __init__(self, ws_url: str, timeout: float = 120.0) -> None:
        try:
            self._socket = websocket.create_connection(
                ws_url, timeout=timeout, suppress_origin=True
            )
        except (OSError, websocket.WebSocketException) as exc:
            raise CrawlError(f"连接 Edge 页面失败：{exc}") from exc
        self._next_id = 0
        self._timeout = timeout

    def evaluate(self, expression: str) -> object:
        self._next_id += 1
        message_id = self._next_id
        message = {
            "id": message_id,
            "method": "Runtime.evaluate",
            "params": {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
                "userGesture": True,
            },
        }
        try:
            self._socket.send(json.dumps(message))
        except (OSError, websocket.WebSocketException) as exc:
            raise CrawlError(f"向 Edge 发送指令失败：{exc}") from exc
        deadline = time.time() + self._timeout
        while time.time() < deadline:
            try:
                raw = self._socket.recv()
            except (OSError, websocket.WebSocketException) as exc:
                raise CrawlError(f"等待 Edge 回应失败：{exc}") from exc
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("id") != message_id:
                continue
            if data.get("error"):
                raise CrawlError(f"Edge 执行出错：{data['error']}")
            result = data.get("result") or {}
            exception = result.get("exceptionDetails")
            if exception:
                raise CrawlError(f"页面内执行失败：{exception.get('text') or exception}")
            return (result.get("result") or {}).get("value")
        raise CrawlError("等待 Edge 回应超时")

    def call(self, method: str, params: dict | None = None) -> dict:
        """发送任意 CDP 命令并返回 result，用于导航与模拟设置。"""
        self._next_id += 1
        message_id = self._next_id
        message = {"id": message_id, "method": method, "params": params or {}}
        try:
            self._socket.send(json.dumps(message))
        except (OSError, websocket.WebSocketException) as exc:
            raise CrawlError(f"向 Edge 发送指令失败：{exc}") from exc
        deadline = time.time() + self._timeout
        while time.time() < deadline:
            try:
                raw = self._socket.recv()
            except (OSError, websocket.WebSocketException) as exc:
                raise CrawlError(f"等待 Edge 回应失败：{exc}") from exc
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("id") != message_id:
                continue
            if data.get("error"):
                raise CrawlError(f"Edge 执行出错：{data['error']}")
            return data.get("result") or {}
        raise CrawlError("等待 Edge 回应超时")

    def close(self) -> None:
        try:
            self._socket.close()
        except (OSError, websocket.WebSocketException):
            pass


def _wait_ready(page: CdpPage, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = page.evaluate("document.readyState")
        if state == "complete":
            return
        time.sleep(0.5)
    raise CrawlError("Danbooru 页面加载超时")


def _check_challenge(page: CdpPage) -> None:
    title = str(page.evaluate("document.title") or "")
    if "just a moment" in title.lower() or "attention required" in title.lower():
        raise CrawlError("Danbooru 出现 Cloudflare 验证，请在 Edge 中完成验证后重试")


def _open_danbooru() -> CdpPage:
    page = _danbooru_page()
    if page is None:
        page = _open_tab(config.DANBOORU_ORIGIN + "/")
        time.sleep(3)
        ready = _wait_page_ready_by_title()
        if ready is None:
            raise CrawlError("Danbooru 标签页没有加载完成，请稍后重试")
        page = ready
    cdp = CdpPage(page["webSocketDebuggerUrl"])
    _wait_ready(cdp)
    _check_challenge(cdp)
    return cdp


def _wait_page_ready_by_title(timeout: float = 30.0) -> dict | None:
    """新标签页刚创建时 target 已存在但页面还在加载，轮询到标题出现为止。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        page = _danbooru_page()
        if page is not None and (page.get("title") or "") not in {"", "about:blank"}:
            return page
        time.sleep(1)
    return _danbooru_page()


def _auth_query() -> str:
    """拼 API 认证参数；用户名与 key 未同时配置时返回空串，按匿名访问。

    Danbooru 的 API 认证要求 login 与 api_key 成对出现，只给其中一个是 401。
    """
    if not (config.DANBOORU_LOGIN and config.DANBOORU_API_KEY):
        return ""
    login = quote(config.DANBOORU_LOGIN, safe="")
    api_key = quote(config.DANBOORU_API_KEY, safe="")
    return f"&login={login}&api_key={api_key}"


def _fetch_json(page: CdpPage, url: str) -> tuple[int, str]:
    """用临时标签页打开 API 地址，在扩展接管页面前读出 JSON 原文。

    当前 Edge 里页面内 fetch Danbooru 会一直挂起（connect-src 与 Cloudflare 挑战
    都会卡住 promise），而直接导航到 API 地址能拿到响应，只是装了会重写
    application/json 页面的扩展，所以要在它注入前抢先读 body.innerText。
    page 参数保留只为兼容调用方。
    """
    target = _open_tab("about:blank")
    cdp = CdpPage(target["webSocketDebuggerUrl"], timeout=30.0)
    try:
        # 页面里装了会重写 application/json 的扩展，先禁掉页面脚本再导航，
        # 这样浏览器会按原始 JSON 文本渲染，扩展脚本没有机会接管。
        cdp.call("Emulation.setScriptExecutionDisabled", {"value": True})
        cdp.call("Page.navigate", {"url": url + _auth_query()})
        decoder = json.JSONDecoder()
        for _ in range(40):
            time.sleep(0.3)
            text = str(cdp.evaluate("document.body ? document.body.innerText : ''") or "").strip()
            if not text.startswith(("[", "{")):
                continue
            try:
                # JSON-Handle 之类的扩展会往正文后面追加提示文字，raw_decode 只取第一个完整值。
                _, end = decoder.raw_decode(text)
            except ValueError:
                continue
            return 200, text[:end]
    finally:
        cdp.close()
        _close_tab(target)
    raise CrawlError("Danbooru 接口没有返回完整 JSON，可能触发了 Cloudflare 验证")


def _post_summary(post: dict) -> dict:
    file_url = post.get("file_url") or post.get("large_file_url") or post.get("sample_url") or ""
    return {
        "id": post.get("id"),
        "file_url": file_url,
        "preview_url": post.get("preview_file_url") or post.get("large_file_url") or file_url,
        "width": post.get("image_width"),
        "height": post.get("image_height"),
        "score": post.get("score"),
        "rating": post.get("rating"),
        "tag_string_general": post.get("tag_string_general") or "",
        "tag_string_character": post.get("tag_string_character") or "",
        "tag_string_copyright": post.get("tag_string_copyright") or "",
    }


def search_posts(tags: str, limit: int = 20, page: int = 1, score: str = "", rating: str = "") -> list[dict]:
    """在 Danbooru 搜索帖子，返回精简后的字段列表。"""
    parts = [tags.strip()]
    score_text = (score or "").strip()
    if score_text:
        parts.append(score_text if score_text.startswith(("score", ">", "<")) else f"score:>{score_text}")
    rating_text = (rating or "").strip()
    if rating_text:
        parts.append(rating_text if rating_text.startswith("rating") else f"rating:{rating_text}")
    query = " ".join(part for part in parts if part)
    url = (
        f"{config.DANBOORU_ORIGIN}/posts.json"
        f"?tags={requests.utils.quote(query)}&limit={limit}&page={page}"
    )
    cdp = _open_danbooru()
    try:
        status, text = _fetch_json(cdp, url)
    finally:
        cdp.close()
    if status == 403:
        raise CrawlError("Danbooru 拒绝访问（403），请在 Edge 中打开 Danbooru 完成验证")
    if status == 401:
        raise CrawlError("Danbooru 要求登录（401），请先在 Edge 中登录 Danbooru 账号")
    if status != 200:
        raise CrawlError(f"Danbooru 返回状态码 {status}")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise CrawlError(f"Danbooru 返回的不是 JSON：{text[:120]}") from exc
    if not isinstance(data, list):
        raise CrawlError("Danbooru 返回格式异常")
    return [_post_summary(post) for post in data if isinstance(post, dict)]


def _post_caption(post: dict) -> str:
    collected: list[str] = []
    for key in ("tag_string_general", "tag_string_character", "tag_string_copyright"):
        for tag in (post.get(key) or "").split():
            tag = tag.strip().lower()
            if not tag or tag in META_TAG_BLACKLIST or tag in collected:
                continue
            collected.append(tag)
    return ", ".join(collected)


def _image_suffix(file_url: str) -> str:
    suffix = Path(file_url.split("?", 1)[0]).suffix.lower()
    return suffix if suffix in IMAGE_SUFFIXES else ".jpg"


def _download_as_base64(page: CdpPage, file_url: str) -> str:
    # 直接 fetch 会被页面 CSP 与 Cloudflare 拦在跨域这一步，改用图片资源加载；
    # cdn.donmai.us 支持跨域，设置 crossOrigin 后 canvas 不会被污染。
    # 单张图片可能长时间不回调，加 60 秒超时避免整批卡死；实测单张约 17 秒。
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(
        _image_suffix(file_url), "image/png"
    )
    script = (
        "new Promise((resolve) => {"
        "  const timer = setTimeout(() => resolve({ status: 0, data: '', reason: '图片加载超时' }), 60000);"
        "  const image = new Image();"
        "  image.crossOrigin = 'anonymous';"
        "  image.onload = () => {"
        "    clearTimeout(timer);"
        "    const canvas = document.createElement('canvas');"
        "    canvas.width = image.naturalWidth;"
        "    canvas.height = image.naturalHeight;"
        "    canvas.getContext('2d').drawImage(image, 0, 0);"
        "    try {"
        f"      resolve({{ status: 200, data: canvas.toDataURL({json.dumps(mime)}, 0.95) }});"
        "    } catch (error) {"
        "      resolve({ status: 0, data: '', reason: String(error) });"
        "    }"
        "  };"
        "  image.onerror = () => { clearTimeout(timer); resolve({ status: 0, data: '', reason: '图片加载失败' }); };"
        f"  image.src = {json.dumps(file_url)};"
        "})"
    )
    result = page.evaluate(script)
    if not isinstance(result, dict):
        raise CrawlError("图片取回格式异常")
    status = int(result.get("status") or 0)
    if status != 200:
        raise CrawlError(f"图片下载失败：{result.get('reason') or status}")
    data_url = str(result.get("data") or "")
    if "," not in data_url:
        raise CrawlError("图片数据为空")
    return data_url.split(",", 1)[1]


def import_posts(posts: list[dict], dataset_dir: Path) -> dict:
    """把预览里选中的帖子写入训练集目录，已存在的跳过。"""
    dataset_dir.mkdir(parents=True, exist_ok=True)
    imported: list[dict] = []
    skipped: list[str] = []
    failed: list[dict] = []
    cdp = _open_danbooru()
    try:
        for post in posts:
            post_id = str(post.get("id") or "").strip()
            file_url = str(post.get("file_url") or "").strip()
            if not post_id.isdigit() or not file_url:
                failed.append({"id": post_id, "reason": "缺少帖子 ID 或图片地址"})
                continue
            image_path = dataset_dir / f"danbooru_{post_id}{_image_suffix(file_url)}"
            caption_path = image_path.with_suffix(".txt")
            if image_path.exists() and caption_path.exists():
                skipped.append(post_id)
                continue
            try:
                payload = _download_as_base64(cdp, file_url)
            except CrawlError as exc:
                failed.append({"id": post_id, "reason": str(exc)})
                continue
            try:
                image_path.write_bytes(base64.b64decode(payload))
            except ValueError:
                failed.append({"id": post_id, "reason": "图片数据解码失败"})
                continue
            caption_path.write_text(_post_caption(post), encoding="utf-8")
            imported.append({"id": post_id, "image": str(image_path)})
    finally:
        cdp.close()
    return {"imported": imported, "skipped": skipped, "failed": failed}


def _load_tasks() -> dict:
    try:
        data = json.loads(config.CRAWL_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_tasks(tasks: dict) -> None:
    config.CRAWL_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CRAWL_STATE_PATH.write_text(
        json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def save_preview(tags: str, posts: list[dict], page: int) -> str:
    """记录一次预览，作为断点续抓的游标（查询、页码、已见 id）。"""
    tasks = _load_tasks()
    task_id = uuid.uuid4().hex[:12]
    tasks[task_id] = {
        "tags": tags,
        "page": page,
        "seen_ids": [post.get("id") for post in posts],
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if len(tasks) > 50:
        ordered = sorted(tasks.items(), key=lambda item: item[1].get("created_at") or "")
        tasks = dict(ordered[-50:])
    _save_tasks(tasks)
    return task_id


def list_tasks() -> list[dict]:
    tasks = _load_tasks()
    return [
        {"task_id": task_id, **task}
        for task_id, task in sorted(
            tasks.items(), key=lambda item: item[1].get("created_at") or "", reverse=True
        )
    ]
