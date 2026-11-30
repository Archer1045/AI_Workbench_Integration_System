"""训练数据集标签体检。

体检顺序固定：写法归一 -> 别名归一 -> 未知标签拼写建议 -> 人数矛盾 -> 编码检测。
拼写建议只在 general 类正式标签里找，用删除索引限制候选，不做全库两两比对。
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from pathlib import Path

# 数据集标注的分隔符：英文逗号为主，兼容中文逗号。
_TAG_SEPARATORS = re.compile(r"[,，]")
_WHITESPACE = re.compile(r"\s+")

# 人数矛盾：单人构图标签与多人标签并存，或 1 人标签与 2 人以上标签并存。
_SOLO_TAGS = {"solo"}
_SINGLE_GIRL_TAGS = {"1girl"}
_SINGLE_BOY_TAGS = {"1boy"}
_MULTI_GIRL_TAGS = {"2girls", "3girls", "4girls", "5girls", "6+girls", "multiple_girls"}
_MULTI_BOY_TAGS = {"2boys", "3boys", "4boys", "5boys", "6+boys", "multiple_boys"}

# 拼写建议的阈值：源标签至少 8 个字符，候选标签至少 100 个帖子，最多 3 个候选。
MIN_SPELLING_LENGTH = 8
MIN_CANDIDATE_POST_COUNT = 100
MAX_SPELLING_CANDIDATES = 3

KIND_NORMALIZE = "normalize"
KIND_ALIAS = "alias"
KIND_SPELLING = "spelling"
KIND_PEOPLE_CONFLICT = "people_conflict"
KIND_ENCODING = "encoding"

ISSUE_KINDS = (
    KIND_NORMALIZE,
    KIND_ALIAS,
    KIND_SPELLING,
    KIND_PEOPLE_CONFLICT,
    KIND_ENCODING,
)


def normalize_tag(raw: str) -> str:
    """把空格统一成下划线并转小写，作为与标签库比对的形式。"""
    return _WHITESPACE.sub("_", raw.strip().lower())


def read_caption(path: Path) -> tuple[str | None, str | None]:
    """读取标注文件，返回 (文本, 编码)。

    文本为 None 表示无法解码；编码为 None 表示文件本身是合法 UTF-8。
    其余编码值表示需要转成 UTF-8，才能和数据集其它文件保持一致。
    """
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace"), "utf-8-bom"
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace"), "utf-16"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030"), "gb18030"
        except UnicodeDecodeError:
            return None, None


def fix_caption_encoding(path: Path) -> bool:
    """把一个非 UTF-8 标注文件转成 UTF-8，成功返回 True。"""
    text, encoding = read_caption(path)
    if text is None or encoding is None:
        return False
    path.write_bytes(text.encode("utf-8"))
    return True


def is_edit_distance_one(left: str, right: str) -> bool:
    """判断两个标签是否恰好差一次插入、删除或替换。"""
    if left == right:
        return False
    if abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(1 for a, b in zip(left, right) if a != b) == 1
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    return any(
        longer[:index] + longer[index + 1:] == shorter
        for index in range(len(longer))
    )


def detect_people_conflict(normalized_tags: list[str]) -> list[str]:
    """返回人数矛盾描述，没有冲突返回空列表。"""
    tagset = set(normalized_tags)
    conflicts: list[str] = []
    if tagset & _SOLO_TAGS:
        multi = tagset & (_MULTI_GIRL_TAGS | _MULTI_BOY_TAGS)
        if multi:
            conflicts.append(f"solo 与 {'/'.join(sorted(multi))} 并存")
    if tagset & _SINGLE_GIRL_TAGS:
        multi = tagset & _MULTI_GIRL_TAGS
        if multi:
            conflicts.append(f"1girl 与 {'/'.join(sorted(multi))} 并存")
    if tagset & _SINGLE_BOY_TAGS:
        multi = tagset & _MULTI_BOY_TAGS
        if multi:
            conflicts.append(f"1boy 与 {'/'.join(sorted(multi))} 并存")
    return conflicts


class TagLibrary:
    """Danbooru 标签库的只读查询封装，每次体检加载一次。"""

    def __init__(self, db_path: Path) -> None:
        if not db_path.exists():
            raise FileNotFoundError(f"标签库不存在：{db_path}")
        self._conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        self._conn.row_factory = sqlite3.Row
        self._tags: set[str] = set()
        self._aliases: dict[str, str] = {}
        self._general_post_counts: dict[str, int] = {}
        self._delete_index: dict[str, list[str]] = {}
        self._load()

    def _load(self) -> None:
        for row in self._conn.execute(
            "SELECT tag, danbooru_category, post_count FROM tags"
        ):
            tag = row["tag"]
            self._tags.add(tag)
            post_count = row["post_count"] or 0
            if row["danbooru_category"] == "general" and post_count >= MIN_CANDIDATE_POST_COUNT:
                self._general_post_counts[tag] = post_count
        for row in self._conn.execute("SELECT alias, tag FROM aliases"):
            self._aliases[row["alias"]] = row["tag"]
        for tag in self._general_post_counts:
            for index in range(len(tag)):
                variant = tag[:index] + tag[index + 1:]
                self._delete_index.setdefault(variant, []).append(tag)

    def classify(self, raw: str) -> dict | None:
        """按体检顺序判定单个标签，返回问题项或 None。"""
        normalized = normalize_tag(raw)
        if normalized != raw and normalized in self._tags:
            return {
                "tag": raw,
                "normalized": normalized,
                "kind": KIND_NORMALIZE,
                "suggestion": normalized,
                "candidates": [normalized],
                "auto_fixable": True,
            }
        if normalized in self._tags:
            return None
        if normalized in self._aliases:
            target = self._aliases[normalized]
            return {
                "tag": raw,
                "normalized": normalized,
                "kind": KIND_ALIAS,
                "suggestion": target,
                "candidates": [target],
                "auto_fixable": True,
            }
        if len(normalized) < MIN_SPELLING_LENGTH:
            return None
        candidates = self._spell_candidates(normalized)
        if not candidates:
            return None
        return {
            "tag": raw,
            "normalized": normalized,
            "kind": KIND_SPELLING,
            "suggestion": candidates[0],
            "candidates": candidates,
            "auto_fixable": False,
        }

    def _spell_candidates(self, normalized: str) -> list[str]:
        """用删除索引找编辑距离为 1 的 general 正式标签。"""
        found: set[str] = set()
        found.update(self._delete_index.get(normalized, []))
        for index in range(len(normalized)):
            variant = normalized[:index] + normalized[index + 1:]
            found.update(self._delete_index.get(variant, []))
        candidates = [tag for tag in found if is_edit_distance_one(normalized, tag)]
        candidates.sort(key=lambda tag: (-self._general_post_counts[tag], tag))
        return candidates[:MAX_SPELLING_CANDIDATES]


def check_dataset(dataset_dir: Path, db_path: Path) -> dict:
    """扫描数据集标注，返回标签问题清单与统计。"""
    library = TagLibrary(db_path)
    issues: list[dict] = []
    counts: defaultdict[str, int] = defaultdict(int)
    tag_total = 0
    files = sorted(dataset_dir.glob("*.txt"))
    for path in files:
        text, encoding = read_caption(path)
        if text is None:
            issues.append({
                "file": path.name,
                "tag": "",
                "normalized": "",
                "kind": KIND_ENCODING,
                "suggestion": "无法识别文件编码，请手动处理",
                "candidates": [],
                "auto_fixable": False,
            })
            counts[KIND_ENCODING] += 1
            continue
        if encoding is not None:
            issues.append({
                "file": path.name,
                "tag": "",
                "normalized": "",
                "kind": KIND_ENCODING,
                "suggestion": f"检测到 {encoding} 编码，建议转为 UTF-8",
                "candidates": [],
                "auto_fixable": True,
            })
            counts[KIND_ENCODING] += 1
        raw_tags = [segment.strip() for segment in _TAG_SEPARATORS.split(text) if segment.strip()]
        tag_total += len(raw_tags)
        normalized_tags: list[str] = []
        for raw in raw_tags:
            normalized_tags.append(normalize_tag(raw))
            issue = library.classify(raw)
            if issue is None:
                continue
            issue["file"] = path.name
            issues.append(issue)
            counts[issue["kind"]] += 1
        conflicts = detect_people_conflict(normalized_tags)
        if conflicts:
            issues.append({
                "file": path.name,
                "tag": "；".join(conflicts),
                "normalized": "",
                "kind": KIND_PEOPLE_CONFLICT,
                "suggestion": "",
                "candidates": [],
                "auto_fixable": False,
            })
            counts[KIND_PEOPLE_CONFLICT] += 1
    return {
        "files": len(files),
        "tag_total": tag_total,
        "issues": issues,
        "counts": {kind: counts.get(kind, 0) for kind in ISSUE_KINDS},
        "issue_total": len(issues),
        "auto_fixable_total": sum(1 for issue in issues if issue["auto_fixable"]),
    }
