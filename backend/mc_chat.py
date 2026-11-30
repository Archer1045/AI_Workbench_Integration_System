"""我的世界对话问答：意图路由 + 数据组装 + LLM 润色。

设计原则：
1. 数据全部来自本地库，LLM 只负责把数据说成人话，不允许编造。
2. 意图用规则优先，命中不了走 Wiki 全文检索，不轻易调 LLM 分类。
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import config
import jieba

import llm

DATA_DIR = config.game_data_dir("mc-data")
DB_PATH = DATA_DIR / "mc_assistant.sqlite"

VERSIONS = ["1.7.10", "1.11", "1.13", "1.16", "1.20", "1.21"]
# 这些版本的流程和现代版差别大（钻石 Y=11、没有下界合金、没有深板岩）
OLD_VERSIONS = ("1.7.10", "1.11", "1.13")

# 意图关键词
RECIPE_WORDS = ("怎么合成", "怎么制作", "怎么做", "配方", "合成表", "需要什么材料", "用什么做")
DIFF_WORDS = ("新增", "加了什么", "加了哪些", "多了什么", "区别", "差异", "对比", "变化")
GUIDE_WORDS = ("怎么获得", "怎么得到", "在哪找", "哪里挖", "怎么挖", "有什么用", "干什么用")
PLAN_WORDS = ("攻略", "发育路线", "发育", "开荒", "怎么玩", "从零开始", "生存指南", "速通", "打法", "怎么过", "路线")

_STRIP_PATTERNS = [
    (re.compile(r"\{\{[^{}]*\}\}"), ""),
    (re.compile(r"\[\[(?:File|文件|Image|图像)[^\]]*\]\]", re.IGNORECASE), ""),
    (re.compile(r"\[\[([^\]|]+)\|([^\]]+)\]\]"), r"\2"),
    (re.compile(r"\[\[([^\]]+)\]\]"), r"\1"),
    (re.compile(r"''+"), ""),
    (re.compile(r"<ref[^>]*>.*?</ref>", re.DOTALL), ""),
    (re.compile(r"<[^>]+>"), ""),
    (re.compile(r"\n{2,}"), "\n"),
]


def _strip_wiki(text: str, limit: int = 1200) -> str:
    t = text or ""
    for pattern, repl in _STRIP_PATTERNS:
        t = pattern.sub(repl, t)
    return t.strip()[:limit]


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _extract_version(q: str) -> str | None:
    m = re.search(r"1\.(?:7\.10|11|12|13|14|15|16|17|18|19|20|21)", q)
    if m:
        v = m.group(0)
        if v in VERSIONS:
            return v
    return None


# 实体词典缓存（进程内一次加载）
_ENTITY_CACHE: list[dict[str, Any]] | None = None
_ENTITY_BY_NAME: dict[str, dict[str, Any]] = {}
_JIEBA_READY = False


def _load_entities() -> list[dict[str, Any]]:
    """加载实体清单并注入 jieba 词典（只做一次）。"""
    global _ENTITY_CACHE, _ENTITY_BY_NAME, _JIEBA_READY
    if _ENTITY_CACHE is not None:
        return _ENTITY_CACHE

    con = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select id, name_zh, name_en, type, icon_file, first_version from entity"
        " where name_zh is not null"
    ).fetchall()
    con.close()

    _ENTITY_CACHE = [dict(r) for r in rows]
    for e in _ENTITY_CACHE:
        name = e["name_zh"]
        if name:
            _ENTITY_BY_NAME[name] = e
            # 名字长的权重高，避免被切成更短的词
            if not _JIEBA_READY:
                jieba.add_word(name, freq=100000, tag="nz")
        if not _JIEBA_READY:
            jieba.add_word(e["id"], freq=50000, tag="nz")
    _JIEBA_READY = True

    return _ENTITY_CACHE


def _find_entities(q: str, con: sqlite3.Connection, limit: int = 6) -> list[dict[str, Any]]:
    """从问句里找候选实体。

    策略（三级）：
    1. jieba 分词后精确命中实体名
    2. 分词结果的词作为实体名的子串（如「下界合金」→「下界合金锭」）
    3. 兜底：问句本身包含完整实体名
    """
    entities = _load_entities()
    seen: set[str] = set()
    found: list[dict[str, Any]] = []

    def _push(entity: dict, matched_by: str) -> None:
        if entity["id"] in seen or len(found) >= limit:
            return
        seen.add(entity["id"])
        found.append({**entity, "_matched_by": matched_by})

    # 第一级：jieba 分词精确命中
    words = [w.strip() for w in jieba.lcut(q) if w.strip()]
    for w in words:
        e = _ENTITY_BY_NAME.get(w)
        if e:
            _push(e, w)
    if found:
        return found

    # 第二级：相邻词组合后做子串匹配（长组合优先，避免「下界」误命中「下界岩」）
    def _substring_hits(token: str) -> int:
        before = len(found)
        for e in entities:
            if e["name_zh"] and token in e["name_zh"]:
                _push(e, token)
            if len(found) >= limit:
                break
        return len(found) - before

    # 先试 3 词、2 词组合，再退回单词
    for span in (3, 2, 1):
        for i in range(len(words) - span + 1):
            token = "".join(words[i : i + span])
            if len(token) < 2:
                continue
            if _substring_hits(token) > 0:
                return found
    return found

    # 第三级：问句里出现完整实体名（长名优先）
    if not found:
        for e in sorted(entities, key=lambda x: -len(x["name_zh"] or "")):
            if e["name_zh"] and e["name_zh"] in q:
                _push(e, "substring")
                if len(found) >= limit:
                    break

    return found


def classify_intent(q: str, entities: list[dict]) -> str:
    """规则优先的意图分类。"""
    has_version = _extract_version(q) is not None
    entity = entities[0] if entities else None

    # 多个候选且问句里没有完整实体名 → 先澄清
    if len(entities) > 1:
        full_hit = any(
            e.get("name_zh") and e["name_zh"] in q for e in entities
        )
        if not full_hit:
            return "clarify"

    # 攻略/路线类：优先于配方与版本判断
    if any(w in q for w in PLAN_WORDS):
        return "plan"

    if any(w in q for w in DIFF_WORDS) and has_version:
        return "version_diff"
    if any(w in q for w in RECIPE_WORDS) and entity:
        return "recipe"
    if any(w in q for w in GUIDE_WORDS) and entity:
        return "guide"
    if entity:
        return "entity"
    if any(w in q for w in DIFF_WORDS):
        return "version_diff"
    return "wiki"


# ── 意图识别：规则兜底后交给 LLM，结果缓存并记日志 ──────────────

_INTENT_CACHE: dict[str, str] = {}
_INTENT_CACHE_MAX = 512
_INTENT_LOG = DATA_DIR / "intent_log.jsonl"

INTENT_LABELS = {
    "recipe": "问某个物品或方块怎么合成、需要什么材料",
    "version_diff": "比较版本差异，或者某个版本新增了什么",
    "guide": "问在哪里找、怎么获得、用什么挖、有什么用途",
    "entity": "问某个物品或生物是什么、属性、介绍",
    "plan": "要一条完整的发展路线或攻略，比如生存攻略、从零开荒",
    "wiki": "其他游戏知识，比如机制、原理、设定、技巧",
}

INTENT_PROMPT = (
    "你是意图分类器。根据用户问题，从下面的标签里选一个，只输出 JSON。\n"
    + "\n".join(f"- {k}: {v}" for k, v in INTENT_LABELS.items())
    + '\n\n输出格式：{"intent": "<标签>", "confidence": <0 到 1 的小数>}'
)


def _classify_with_llm(q: str, entities: list[dict]) -> tuple[str | None, float]:
    """规则落到 wiki 兜底时，让 LLM 再判一次。返回 (意图, 置信度)。

    本地模型不可用时直接返回 (None, 0)，调用方保留规则结果。
    """
    key = q.strip()
    cached = _INTENT_CACHE.get(key)
    if cached:
        return cached, 1.0

    if not llm.is_available():
        return None, 0.0

    try:
        hint = ""
        if entities:
            names = "、".join(e["name_zh"] or e["id"] for e in entities[:3])
            hint = f"\n（已识别到实体：{names}）"
        raw = llm.chat(
            [
                {"role": "system", "content": INTENT_PROMPT},
                {"role": "user", "content": q + hint},
            ],
            temperature=0.0,
            max_tokens=80,
            timeout=25,
            think=False,
        )
        m = re.search(r"\{[^{}]*\}", raw or "")
        if not m:
            return None, 0.0
        obj = json.loads(m.group(0))
        intent = str(obj.get("intent", "")).strip()
        if intent not in INTENT_LABELS:
            return None, 0.0
        conf = float(obj.get("confidence", 0))
        conf = max(0.0, min(1.0, conf))
        if len(_INTENT_CACHE) >= _INTENT_CACHE_MAX:
            _INTENT_CACHE.clear()
        _INTENT_CACHE[key] = intent
        return intent, conf
    except Exception as exc:
        print(f"[mc_chat] 意图分类 LLM 失败: {str(exc)[:120]}")
        return None, 0.0


def _log_intent(q: str, intent: str, source: str, confidence: float = 1.0) -> None:
    """记录每次意图判断，便于复盘（追加到 jsonl，不影响主库）。"""
    try:
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "q": q,
            "intent": intent,
            "source": source,
            "confidence": round(confidence, 2),
        }
        with open(_INTENT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _wiki_keywords(q: str, limit: int = 8) -> str:
    """把整句切成 FTS 关键词，避免整句 LIKE 检索不到。"""
    words = [w.strip() for w in jieba.lcut(q) if w.strip()]
    words = [w for w in words if len(w) >= 2]
    return " ".join(words[:limit])


def _get_recipes(con: sqlite3.Connection, entity_id: str) -> list[dict]:
    rows = con.execute(
        "select version, recipe_type, shape_json, ingredients_json, result_count"
        " from recipe where entity_id = ? order by version",
        (entity_id,),
    ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "version": r["version"],
                "type": r["recipe_type"],
                "shape": json.loads(r["shape_json"]) if r["shape_json"] else None,
                "ingredients": json.loads(r["ingredients_json"]) if r["ingredients_json"] else None,
                "result_count": r["result_count"],
            }
        )
    return out


def _material_names(con: sqlite3.Connection, ids: set[str]) -> dict[str, str]:
    """材料 id -> 中文名（缺失时回退到英文名）。"""
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    result: dict[str, str] = {}
    for r in con.execute(
        f"select id, name_zh, name_en from entity where id in ({ph})", tuple(ids)
    ):
        result[r["id"]] = r["name_zh"] or r["name_en"] or r["id"]
    for i in ids:
        result.setdefault(i, i)
    return result


def _material_icons(con: sqlite3.Connection, materials: set[str]) -> dict[str, str]:
    if not materials:
        return {}
    ph = ",".join("?" * len(materials))
    result: dict[str, str] = {}
    for r in con.execute(
        f"select id, icon_file from entity where id in ({ph})", tuple(materials)
    ):
        if r["icon_file"]:
            result[r["id"]] = f"/api/mc/icon/{r['icon_file']}"
    return result


def _search_wiki(con: sqlite3.Connection, q: str, limit: int = 3) -> list[dict]:
    try:
        rows = con.execute(
            "select p.title, p.content, bm25(page_fts) as score"
            " from page_fts join page p on p.id = page_fts.rowid"
            " where page_fts match ? order by score limit ?",
            (q, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [
        {"title": r["title"], "text": _strip_wiki(r["content"], 1000)} for r in rows
    ]


def _legacy_page(
    con: sqlite3.Connection,
    ver: str | None,
    entity: dict | None = None,
    q: str = "",
) -> dict | None:
    """旧版本专属条目：标题以版本号开头、且包含实体名或问题关键词。

    例如问「1.7.10 钻石在哪挖」，优先返回「1.7.10 钻石分布与挖法」，
    而不是现代版的「钻石矿石」页面；实体没匹配上时用问句关键词兜底。
    """
    if not ver:
        return None
    cands: list[str] = []
    if entity:
        cands += [entity.get("name_zh"), entity.get("name_en")]
    if q:
        cands += [w for w in jieba.cut(q) if len(w) >= 2]
    # 去掉版本号本身和纯数字，否则「1.7.10」会命中所有条目标题
    cands = [
        c
        for c in cands
        if c and c != ver and not c.replace(".", "").isdigit() and len(c) >= 2
    ]
    if not cands:
        return None
    rows = con.execute(
        "select title, content from page where title like ?", (f"{ver} %",)
    ).fetchall()
    prefix_len = len(ver) + 1
    for row in rows:
        body = row["title"][prefix_len:]
        for c in cands:
            if c in body:
                return {"title": row["title"], "content": row["content"]}
    return None


def _version_diff(con: sqlite3.Connection, frm: str, to: str, limit: int = 30) -> dict:
    if frm not in VERSIONS or to not in VERSIONS:
        frm, to = "1.7.10", "1.21"
    old = {
        r["entity_id"]
        for r in con.execute(
            "select entity_id from entity_version where version = ?", (frm,)
        )
    }
    rows = con.execute(
        "select ev.entity_id, e.name_zh, e.type, e.icon_file"
        " from entity_version ev join entity e on e.id = ev.entity_id"
        " where ev.version = ?",
        (to,),
    ).fetchall()
    added = [
        {
            "id": r["entity_id"],
            "name_zh": r["name_zh"],
            "type": r["type"],
            "icon_url": f"/api/mc/icon/{r['icon_file']}" if r["icon_file"] else None,
        }
        for r in rows
        if r["entity_id"] not in old
    ]
    added.sort(key=lambda x: x["name_zh"] or x["id"])
    return {"from": frm, "to": to, "total": len(added), "items": added[:limit]}


def _build_context(intent: str, q: str, con: sqlite3.Connection, entity: dict | None) -> tuple[str, dict]:
    """组装给 LLM 的上下文，返回（上下文文本，结构化数据）。"""
    data: dict[str, Any] = {"intent": intent}
    lines: list[str] = []

    if intent == "recipe" and entity:
        recipes = _get_recipes(con, entity["id"])
        data["entity"] = _entity_payload(entity)
        data["recipes"] = recipes[:6]
        mats = set()
        for r in recipes:
            if r["shape"]:
                for row in r["shape"]:
                    for m in row:
                        if m:
                            mats.add(m)
            if r["ingredients"]:
                for m in r["ingredients"]:
                    if m:
                        mats.add(m)
        data["material_icons"] = _material_icons(con, mats)
        names = _material_names(con, mats)
        lines.append(f"物品：{entity['name_zh'] or entity['name_en']}（{entity['id']}）")
        lines.append(f"配方数量：{len(recipes)}")
        for r in recipes[:4]:
            if r["shape"]:
                grid = " / ".join(
                    " ".join(names.get(m, m) if m else "空" for m in row) for row in r["shape"]
                )
                lines.append(
                    f"[{r['version']}] 有序合成（逐行）：{grid} → 产出 {r['result_count']} 个"
                )
            else:
                mats_txt = "、".join(names.get(m, m) for m in r["ingredients"] if m)
                lines.append(
                    f"[{r['version']}] 无序合成：{mats_txt} → 产出 {r['result_count']} 个"
                )

    elif intent == "version_diff":
        # 语义区分：
        #   「1.21 新增了什么」      -> 对比上一个版本（1.20 -> 1.21）
        #   「1.7.10 到 1.21 加了什么」-> 对比这两个版本
        all_versions = sorted(VERSIONS, key=lambda v: [int(x) for x in v.split(".")])
        mentioned = [v for v in all_versions if v in q]
        if len(mentioned) >= 2:
            frm, to = mentioned[0], mentioned[-1]
        elif len(mentioned) == 1:
            to = mentioned[0]
            idx = all_versions.index(to)
            frm = all_versions[idx - 1] if idx > 0 else all_versions[0]
        else:
            frm, to = "1.7.10", "1.21"
        diff = _version_diff(con, frm, to)
        data["diff"] = diff
        lines.append(f"版本 {frm} → {to} 新增 {diff['total']} 个物品/方块")
        sample = [x["name_zh"] or x["id"] for x in diff["items"][:20]]
        lines.append(f"新增样例（共 {diff['total']} 个，以下为前 20 个）：{'、'.join(sample)}")

    elif intent in ("entity", "guide") and entity:
        data["entity"] = _entity_payload(entity)
        recipes = _get_recipes(con, entity["id"])
        data["recipes"] = recipes[:3]
        mats = set()
        for r in recipes[:3]:
            if r["shape"]:
                for row in r["shape"]:
                    for m in row:
                        if m:
                            mats.add(m)
            if r["ingredients"]:
                for m in r["ingredients"]:
                    if m:
                        mats.add(m)
        data["material_icons"] = _material_icons(con, mats)

        lines.append(f"物品：{entity['name_zh'] or entity['name_en']}（{entity['id']}）")
        lines.append(f"首次出现版本：{entity['first_version']}")

        # 旧版本专属条目优先：问句里带了 1.7.10 这类版本号时，
        # 先找「1.7.10 xxx」页面，避免拿现代版资料回答老版本问题。
        ver = _extract_version(q)
        legacy = _legacy_page(con, ver, entity)
        if legacy:
            text = _strip_wiki(legacy["content"], 1200)
            lines.append(f"版本专属条目「{legacy['title']}」内容：")
            lines.append(text[:1000])
            data["wiki_title"] = legacy["title"]
            data["legacy"] = True
        else:
            # 取 Wiki 正文
            page_title = entity["name_zh"] or entity["name_en"]
            page = con.execute(
                "select title, content from page where title = ?", (page_title,)
            ).fetchone()
            if not page:
                found = _search_wiki(con, page_title, 1)
                if found:
                    lines.append(f"Wiki 页面「{found[0]['title']}」内容摘录：")
                    lines.append(found[0]["text"][:800])
                    data["wiki_title"] = found[0]["title"]
            else:
                text = _strip_wiki(page["content"], 1000)
                lines.append(f"Wiki 页面「{page['title']}」内容摘录：")
                lines.append(text[:800])
                data["wiki_title"] = page["title"]

    else:
        # 整句 LIKE 基本搜不到，先用 jieba 关键词；仍为空再退回整句
        kw = _wiki_keywords(q)
        found = _search_wiki(con, kw, 3) if kw else []
        if not found:
            found = _search_wiki(con, q, 3)
        data["wiki_results"] = [{"title": x["title"], "snippet": x["text"][:200]} for x in found]
        if found:
            lines.append("Wiki 检索结果：")
            for x in found:
                lines.append(f"【{x['title']}】{x['text'][:400]}")

    return "\n".join(lines), data


def _entity_payload(entity: dict) -> dict:
    return {
        "id": entity["id"],
        "name_zh": entity.get("name_zh"),
        "name_en": entity.get("name_en"),
        "type": entity.get("type"),
        "icon_url": f"/api/mc/icon/{entity['icon_file']}" if entity.get("icon_file") else None,
        "first_version": entity.get("first_version"),
    }


SYSTEM_PROMPT = (
    "你是「我的世界」助手。用户玩过 1.7.10，现在想了解新版本内容。\n"
    "规则：\n"
    "1. 只根据下面提供的资料回答，不要编造资料里没有的内容。\n"
    "2. 如果资料不足，直接说「资料里没有这部分」。\n"
    "3. 回答用中文，简洁，2-4 句话，不要罗列大段清单（清单由界面单独展示）。\n"
    "4. 不要输出 Markdown 表格或代码块。"
)


def prepare(q: str) -> tuple[dict, str]:
    """第一步：查数据、组装上下文。返回 (data, context)。

    若需要澄清，data 里带 clarify 标记，context 为空。
    """
    con = _conn()
    try:
        entities = _find_entities(q, con)
        intent = classify_intent(q, entities)
        source = "rule"
        confidence = 1.0

        # 规则没命中时会落到 wiki 兜底，这时交给 LLM 再判一次
        if intent == "wiki":
            llm_intent, llm_conf = _classify_with_llm(q, entities)
            if llm_intent and llm_conf >= 0.6:
                intent = llm_intent
                source = "llm"
                confidence = llm_conf

        _log_intent(q, intent, source, confidence)

        entity = entities[0] if entities else None

        # 版本专属条目优先：问句带旧版本号时先查「1.7.10 xxx」，
        # 命中就不走澄清、也不走现代版实体页。
        ver = _extract_version(q)
        legacy = _legacy_page(con, ver, entity, q)
        if legacy:
            context = (
                f"版本专属条目「{legacy['title']}」内容：\n"
                f"{_strip_wiki(legacy['content'], 1200)}"
            )
            return (
                {
                    "intent": "guide",
                    "query": q,
                    "intent_source": source,
                    "legacy": True,
                    "wiki_title": legacy["title"],
                },
                context,
            )

        # 需要澄清：直接把候选返回，不走 LLM
        if intent == "clarify":
            names = "、".join(e["name_zh"] or e["name_en"] for e in entities[:6])
            return (
                {
                    "intent": "clarify",
                    "query": q,
                    "intent_source": source,
                    "text": f"「{q}」在资料里对应多个条目：{names}。你想查哪一个？",
                    "candidates": [
                        {
                            "id": e["id"],
                            "name_zh": e["name_zh"],
                            "name_en": e["name_en"],
                            "type": e["type"],
                            "icon_url": f"/api/mc/icon/{e['icon_file']}"
                            if e.get("icon_file")
                            else None,
                        }
                        for e in entities[:6]
                    ],
                },
                "",
            )

        # 攻略/路线类：直接出流程图，不走检索
        if intent == "plan":
            plan = build_plan(q)
            plan["intent"] = "plan"
            plan["query"] = q
            plan["intent_source"] = source
            return plan, ""

        context, data = _build_context(intent, q, con, entity)
        data["query"] = q
        data["intent_source"] = source
        return data, context
    finally:
        try:
            con.close()
        except Exception:
            pass


def build_messages(q: str, context: str) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"资料：\n{context}\n\n问题：{q}"},
    ]


def _recipe_text(data: dict) -> str:
    """把配方数据渲染成固定格式的文本（不走 LLM，保证稳定）。"""
    entity = data.get("entity") or {}
    recipes = data.get("recipes") or []
    if not recipes:
        return ""

    # 收集所有材料 id，统一转中文
    all_ids: set[str] = set()
    for r in recipes[:4]:
        for row in r.get("shape") or []:
            all_ids.update(m for m in row if m)
        all_ids.update(m for m in (r.get("ingredients") or []) if m)

    names: dict[str, str] = {}
    con = _conn()
    try:
        names = _material_names(con, all_ids)
    finally:
        try:
            con.close()
        except Exception:
            pass

    def zh(mid: str) -> str:
        return names.get(mid, mid)

    name = entity.get("name_zh") or entity.get("name_en") or "该物品"
    lines = [f"「{name}」共有 {len(recipes)} 条配方："]

    for r in recipes[:4]:
        ver = r.get("version") or ""
        if r.get("shape"):
            grid = " / ".join(
                " ".join(zh(m) if m else "空" for m in row) for row in r["shape"]
            )
            lines.append(f"[{ver}] 有序合成（逐行）：{grid} → 产出 {r.get('result_count')} 个")
        elif r.get("ingredients"):
            mats = "、".join(zh(m) for m in r["ingredients"] if m)
            lines.append(f"[{ver}] 无序合成：{mats} → 产出 {r.get('result_count')} 个")
    return "\n".join(lines)


def answer(q: str) -> dict:
    """非流式：一次性返回完整回复。"""
    data, context = prepare(q)

    # clarify 分支已经带了 text
    if data.get("intent") == "clarify":
        return data

    # recipe 用模板输出，保证答案稳定（不依赖 LLM 措辞）
    if data.get("intent") == "recipe" and data.get("recipes"):
        rendered = _recipe_text(data)
        if rendered:
            data["text"] = rendered
            return data

    text = ""
    if llm.is_available() and context:
        try:
            text = llm.chat(
                build_messages(q, context),
                temperature=0.3,
                max_tokens=400,
                timeout=90,
                think=False,
            ).strip()
        except Exception as exc:
            data["llm_error"] = str(exc)[:200]
    if not text:
        text = _fallback_text(data["intent"], data)

    data["text"] = text
    return data


def _fallback_text(intent: str, data: dict) -> str:
    if intent == "recipe" and data.get("recipes"):
        return f"找到 {len(data['recipes'])} 条配方，见下方合成表。"
    if intent == "version_diff" and data.get("diff"):
        return f"新增 {data['diff']['total']} 个物品/方块，见下方列表。"
    if data.get("entity"):
        e = data["entity"]
        return f"{e['name_zh'] or e['name_en']}，首次出现在 {e['first_version']}。"
    wiki = data.get("wiki_results") or []
    if wiki:
        titles = "、".join(x["title"] for x in wiki[:3])
        return f"资料里没有直接对应的条目，但相关页面有：{titles}。可以换个更具体的名字再问。"
    return "资料里没有找到相关内容。可以试试更具体的物品名，比如「下界合金锭」而不是「下界合金」。"

PLAN_SYSTEM_PROMPT = """你是「我的世界」攻略规划助手。根据用户的目标，生成一张 Mermaid 流程图。

规则：
1. 只输出 Mermaid 代码，不要任何解释、不要 Markdown 代码块标记。
2. 使用 `graph LR` 或 `graph TD`。
3. 节点文字用中文，简短（不超过 10 字）。
4. 节点 id 用数字，如 A1、A2，避免特殊字符。
5. 步骤控制在 6-12 个，符合真实游戏流程。
6. 涉及具体物品时用中文名。

示例输出：
graph LR
  A1[出生] --> A2[砍树]
  A2 --> A3[木镐]
  A3 --> A4[石镐]
  A4 --> A5[铁矿]
  A5 --> A6[铁镐]
"""

# 常见目标的兜底模板（LLM 不可用时使用）
PLAN_TEMPLATES = {
    "生存": """graph LR
  A1[出生] --> A2[砍树]
  A2 --> A3[工作台+木镐]
  A3 --> A4[挖石头]
  A4 --> A5[石镐石剑]
  A5 --> A6[找铁矿]
  A6 --> A7[烧铁]
  A7 --> A8[铁镐铁甲]
  A8 --> A9[挖钻石]
  A9 --> A10[钻石装备]
  A10 --> A11[去下界]
  A11 --> A12[打烈焰人]
  A12 --> A13[找要塞]
  A13 --> A14[末地传送门]
  A14 --> A15[击败末影龙]""",
    # 1.7.10 ~ 1.13 的旧版流程：钻石在 Y=11，没有下界合金
    "生存_旧版": """graph LR
  A1[出生] --> A2[砍树]
  A2 --> A3[工作台+木镐]
  A3 --> A4[挖石头]
  A4 --> A5[石镐石剑]
  A5 --> A6[挖铁矿]
  A6 --> A7[熔炉烧铁]
  A7 --> A8[铁镐铁甲]
  A8 --> A9[挖钻石 Y=11]
  A9 --> A10[钻石镐]
  A10 --> A11[挖黑曜石]
  A11 --> A12[做打火石]
  A12 --> A13[进下界]
  A13 --> A14[打烈焰人]
  A14 --> A15[找要塞]
  A15 --> A16[末地门]
  A16 --> A17[击败末影龙]""",
    "钻石": """graph LR
  A1[准备铁镐] --> A2[挖到 Y=-59]
  A2 --> A3[找钻石矿]
  A3 --> A4[铁镐开挖]
  A4 --> A5[钻石]
  A5 --> A6[钻石装备]
  A6 --> A7[做附魔台]
  A7 --> A8[附魔]""",
    "下界": """graph LR
  A1[挖黑曜石] --> A2[做打火石]
  A2 --> A3[搭传送门]
  A3 --> A4[进入下界]
  A4 --> A5[找堡垒遗迹]
  A5 --> A6[打烈焰人]
  A6 --> A7[拿烈焰棒]
  A7 --> A8[合成烈焰粉]""",
    "末影龙": """graph LR
  A1[钻石装备] --> A2[进下界]
  A2 --> A3[打烈焰人]
  A3 --> A4[烈焰粉+末影珍珠]
  A4 --> A5[合成末影之眼]
  A5 --> A6[找到要塞]
  A6 --> A7[激活末地门]
  A7 --> A8[进末地]
  A8 --> A9[炸水晶]
  A9 --> A10[击败末影龙]""",
    "附魔": """graph LR
  A1[挖钻石] --> A2[做附魔台]
  A2 --> A3[做书架]
  A3 --> A4[摆满15个书架]
  A4 --> A5[攒经验]
  A5 --> A6[附魔装备]""",
    "村民": """graph LR
  A1[找村庄] --> A2[做床和工作台]
  A2 --> A3[安置村民]
  A3 --> A4[放讲台]
  A4 --> A5[刷图书管理员]
  A5 --> A6[换经验修补]""",
    "刷怪": """graph LR
  A1[选刷怪点] --> A2[挖刷怪塔]
  A2 --> A3[做水流]
  A3 --> A4[做掉落通道]
  A4 --> A5[挂机刷经验]""",
    "农业": """graph LR
  A1[找水边] --> A2[锄地]
  A2 --> A3[种小麦]
  A3 --> A4[等成熟]
  A4 --> A5[收割]
  A5 --> A6[做面包]""",
}


_NODE_RE = re.compile(r"([A-Za-z]+\d*)\[([^\]]+)\]")


def _parse_mermaid(src: str) -> dict:
    """把「graph LR / A1[出生] --> A2[砍树]」解析成前端可直接渲染的节点边。

    只处理模板里用的这种简单链式写法，遇到解析不了的行就跳过，
    保证旧模板不用改。
    """
    labels: dict[str, str] = {}
    order: list[str] = []
    edges: list[dict] = []
    for line in src.splitlines():
        line = line.strip()
        if not line or line.startswith("graph"):
            continue
        parts = [p.strip() for p in line.split("-->")]
        ids: list[str] = []
        ok = True
        for p in parts:
            m = _NODE_RE.fullmatch(p)
            if m:
                nid, label = m.group(1), m.group(2)
                if nid not in labels:
                    order.append(nid)
                labels[nid] = label
                ids.append(nid)
            elif re.fullmatch(r"[A-Za-z]+\d*", p):
                # 只写 ID 不写标签（如 `A2 --> A3[工作台]`），标签后面再补
                if p not in labels:
                    labels[p] = p
                    order.append(p)
                ids.append(p)
            else:
                ok = False
                break
        if ok:
            for a, b in zip(ids, ids[1:]):
                edges.append({"source": a, "target": b})
    nodes = [{"id": nid, "label": labels[nid]} for nid in order]
    return {"nodes": nodes, "edges": edges}


def _pick_template(goal: str) -> str | None:
    ver = _extract_version(goal)
    for key, tpl in PLAN_TEMPLATES.items():
        if key.endswith("_旧版"):
            continue
        if key in goal:
            if ver in OLD_VERSIONS:
                old = PLAN_TEMPLATES.get(f"{key}_旧版")
                if old:
                    return old
            return tpl
    return None



def build_plan(goal: str) -> dict:
    """根据目标生成 Mermaid 流程图。模板优先，未命中再走 LLM。"""
    goal = (goal or "").strip()
    if not goal:
        return {"goal": "", "diagram": "", "source": "none", "text": "请说明你想规划什么目标。"}

    # 优先匹配模板（秒出）
    tpl = _pick_template(goal)
    if tpl:
        return {
            "goal": goal,
            "diagram": tpl,
            "plan": _parse_mermaid(tpl),
            "source": "template",
            "text": f"已为「{goal}」生成规划图。",
        }

    # 模板没覆盖才走 LLM
    if llm.is_available():
        try:
            messages = [
                {"role": "system", "content": PLAN_SYSTEM_PROMPT},
                {"role": "user", "content": f"目标：{goal}"},
            ]
            raw = llm.chat(
                messages, temperature=0.4, max_tokens=400, timeout=180, think=False
            )
            raw = raw.strip()
            raw = re.sub(r"^```(?:mermaid)?\s*", "", raw)
            raw = re.sub(r"\s*```$", "", raw)
            if "graph " in raw:
                return {
                    "goal": goal,
                    "diagram": raw,
                    "plan": _parse_mermaid(raw),
                    "source": "llm",
                    "text": f"已为「{goal}」生成规划图。",
                }
        except Exception as exc:
            print(f"[mc_chat] 规划图 LLM 失败: {str(exc)[:100]}")

    return {
        "goal": goal,
        "diagram": "",
        "plan": {"nodes": [], "edges": []},
        "source": "none",
        "text": (
            f"暂时无法为「{goal}」生成规划图。"
            "可以试试「生存路线」「钻石流程」「下界准备」「末影龙」「附魔」「村民」「刷怪」「农业」这些目标。"
        ),
    }
